#!/usr/bin/env python3
"""Clone -> export -> publish -> delete. Never executes repository code."""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import gzip
import hashlib
import importlib.metadata
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import fcntl
import time
import multiprocessing
import resource
import zipfile
from datetime import datetime, timezone
from contextlib import ExitStack

VERSION = "1.0"
csv.field_size_limit(sys.maxsize)
EXTENSIONS = {
    "py": "python", "pyi": "python", "js": "javascript", "jsx": "javascript",
    "mjs": "javascript", "cjs": "javascript", "ts": "typescript", "tsx": "tsx",
    "c": "c", "h": "c", "cc": "cpp", "cpp": "cpp", "cxx": "cpp", "hpp": "cpp",
    "java": "java", "cs": "csharp", "go": "go", "rs": "rust", "rb": "ruby",
    "php": "php", "sh": "bash", "bash": "bash", "r": "r", "jl": "julia",
    "kt": "kotlin", "kts": "kotlin", "swift": "swift", "m": "objc",
    "lua": "lua", "pl": "perl", "pm": "perl", "scala": "scala", "dart": "dart",
    "ex": "elixir", "exs": "elixir", "erl": "erlang", "hs": "haskell",
    "sql": "sql", "css": "css", "scss": "scss", "html": "html", "htm": "html",
    "xml": "xml", "yaml": "yaml", "yml": "yaml", "toml": "toml",
    "ini": "ini", "cfg": "ini", "jsonc": "json", "vue": "vue",
    "svelte": "svelte", "f": "fortran", "f90": "fortran", "f95": "fortran",
    "ps1": "powershell", "tex": "latex", "cmake": "cmake", "nix": "nix",
    "clj": "clojure", "cljs": "clojure", "groovy": "groovy", "bat": "batch",
}
DOC_EXTENSIONS = {"md", "markdown", "mdown", "rst", "txt", "text", "adoc", "asciidoc",
                  "org", "rdoc", "wiki", "html", "htm", "tex", "pdf", "docx", "odt",
                  "doc", "rtf", "ipynb", "man"}
DOC_DIRS = {"doc", "docs", "documentation", "help", "manual", "manuals", "guides", "wiki"}
SCHEMAS = {
    "refs.csv.gz": ["repository", "ref", "object_id", "object_type", "peeled_object_id"],
    "commits.csv.gz": ["repository", "commit", "tree", "parents_json", "author_name", "author_email",
                       "author_timestamp", "author_timezone", "committer_name", "committer_email",
                       "committer_timestamp", "committer_timezone", "encoding", "message", "raw_object_base64"],
    "files.csv.gz": ["repository", "snapshot_commit", "path", "path_bytes_base64", "mode", "object_id",
                     "size_bytes", "sha256", "raw_blob", "language", "document_reasons_json",
                     "comment_status", "comment_count", "document_status", "document_count", "encoding"],
    "comments.csv.gz": ["repository", "snapshot_commit", "path", "path_bytes_base64", "object_id", "source_unit", "language", "kind",
                        "start_line", "end_line", "start_byte", "end_byte", "text", "parser_has_errors"],
    "documents.csv.gz": ["repository", "snapshot_commit", "path", "path_bytes_base64", "object_id", "kind", "unit",
                         "detection_reasons_json", "text", "extraction_status", "encoding"],
}


def now():
    return datetime.now(timezone.utc).isoformat()


def dump(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def sync_export(folder):
    """Close writes first, then flush saved data and directory entries before cleanup."""
    for path in folder.rglob("*"):
        if path.is_file():
            with path.open("rb") as f:
                os.fsync(f.fileno())
    for path in [folder / "blobs", folder, folder.parent]:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def git_env():
    env = os.environ.copy()
    # Ignore user filters/configuration; no checkout, submodule update, or LFS download.
    for key in list(env):
        if key.startswith("GIT_"):
            del env[key]
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_TERMINAL_PROMPT="0", GIT_LFS_SKIP_SMUDGE="1")
    return env


def folder_bytes(folder):
    total = 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except FileNotFoundError:
            pass  # Git may atomically rename temporary pack files during monitoring.
    return total


class ExportBudget:
    """Count compressed bytes at write time; probe free space at most every 2s.

    This is a logical-byte budget (like folder_bytes), not allocated blocks/quota.
    Every compressed write is bounded, including gzip headers and trailers.
    """
    def __init__(self, folder, maximum, floor):
        self.folder, self.maximum, self.floor = folder, maximum, floor
        self.written = 0
        self.next_probe = 0

    def check_space(self, force=False):
        current = time.monotonic()
        if force or current >= self.next_probe:
            if shutil.disk_usage(self.folder).free < self.floor:
                raise ValueError("Export free-space floor reached; clone retained")
            self.next_probe = current + 2

    def wrap(self, handle):
        budget = self
        class Sink:
            name = handle.name
            def write(self, data):
                budget.check_space()
                if len(data) > budget.maximum - budget.written:
                    raise ValueError("Export storage budget reached; clone retained")
                count = handle.write(data)
                budget.written += count
                return count
            def flush(self):
                return handle.flush()
        return Sink()


class HashingWriter:
    def __init__(self, destination):
        self.destination = destination
        self.digest = hashlib.sha256()

    def write(self, data):
        self.destination.write(data)
        self.digest.update(data)


def run_git(repo, *args, timeout=3600, monitored_folder=None, max_bytes=20 * 1024**3, disk_floor=5 * 1024**3):
    command = ["git", "-c", "core.hooksPath=" + os.devnull]
    if repo is not None:
        command += ["-C", str(repo)]
    p = subprocess.Popen(command + list(args), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         env=git_env(), start_new_session=True)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, err = p.communicate(timeout=min(2, max(0.01, deadline - time.monotonic())) if monitored_folder else timeout)
                break
            except subprocess.TimeoutExpired:
                if not monitored_folder or time.monotonic() >= deadline:
                    raise
                if folder_bytes(monitored_folder) > max_bytes:
                    raise ValueError("Clone exceeds size budget; partial clone retained")
                if shutil.disk_usage(monitored_folder.parent).free < disk_floor:
                    raise ValueError("Scratch free-space floor reached; partial clone retained")
    except BaseException:
        if p.poll() is None:
            os.killpg(p.pid, signal.SIGKILL)
        p.wait()
        raise
    if p.returncode:
        raise RuntimeError(f"git {args[0]} failed ({p.returncode}): " + err.decode("utf-8", "replace")[-4000:])
    return out


class Objects:
    """One persistent git process; object sizes frame output without text delimiters."""
    def __init__(self, repo):
        self.p = subprocess.Popen(["git", "-C", str(repo), "cat-file", "--batch"],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, env=git_env())

    def read(self, oid, destination=None, size_limit=None):
        self.p.stdin.write(oid.encode("ascii") + b"\n")
        self.p.stdin.flush()
        fields = self.p.stdout.readline().split()
        if len(fields) != 3 or fields[0].decode() != oid:
            raise RuntimeError(f"Missing or invalid Git object: {oid}")
        kind, size = fields[1].decode(), int(fields[2])
        if size_limit is not None and size > size_limit:
            raise ValueError("Git object exceeds remaining export size budget; clone retained")
        remaining, chunks = size, []
        while remaining:
            block = self.p.stdout.read(min(remaining, 1024 * 1024))
            if not block:
                raise RuntimeError("Truncated git object")
            if destination is None:
                chunks.append(block)
            else:
                destination.write(block)
            remaining -= len(block)
        if self.p.stdout.read(1) != b"\n":
            raise RuntimeError("Invalid git object framing")
        return kind, size, b"".join(chunks)

    def close(self):
        self.p.stdin.close()
        self.p.stdout.close()
        if self.p.wait(timeout=15):
            raise RuntimeError("git cat-file failed")


def decode_text(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16"), "utf-16"
    if b"\x00" in data[:8192]:
        raise ValueError("binary content")
    try:
        return data.decode("utf-8-sig"), "utf-8-sig" if data.startswith(b"\xef\xbb\xbf") else "utf-8"
    except UnicodeDecodeError:
        from charset_normalizer import from_bytes
        best = from_bytes(data).best()
        if best is None or best.chaos > 0.1:
            raise ValueError("unrecognized text encoding")
        return str(best), "inferred:" + best.encoding


def language_for(path, data=b""):
    name = PurePosixPath(path).name.lower()
    ext = PurePosixPath(path).suffix.lower().lstrip(".")
    if name.startswith("dockerfile"):
        return "dockerfile"
    if name in {"makefile", "gnumakefile"}:
        return "make"
    if name == "cmakelists.txt":
        return "cmake"
    if ext in EXTENSIONS:
        return EXTENSIONS[ext]
    line = data.split(b"\n", 1)[0].decode("ascii", "ignore")
    if line.startswith("#!"):
        for interpreter, lang in [("python", "python"), ("bash", "bash"), ("/sh", "bash"),
                                  ("ruby", "ruby"), ("node", "javascript"), ("perl", "perl")]:
            if interpreter in line:
                return lang
    return ""


def document_reasons(path):
    p = PurePosixPath(path)
    name, ext = p.name.lower(), p.suffix.lower().lstrip(".")
    reasons = []
    if re.match(r"^(readme|contributing|license|licence|copying|notice|changelog|authors|install|help|manual)([._-]|$)", name):
        reasons.append("document_name")
    if ext in DOC_EXTENSIONS or re.fullmatch(r"[1-9]", ext):
        reasons.append("document_extension")
    if DOC_DIRS.intersection(part.lower() for part in p.parts[:-1]):
        reasons.append("document_directory")
    return reasons


def extract_comments(path, data):
    if PurePosixPath(path).suffix.lower() == ".ipynb":
        try:
            book = json.loads(data)
            lang = book.get("metadata", {}).get("language_info", {}).get("name", "")
            extension = {"python": "py", "javascript": "js", "r": "r", "julia": "jl"}.get(lang.lower())
            if not extension:
                return [], "notebook_language_unmapped", ""
            all_rows, statuses = [], []
            for index, cell in enumerate(book.get("cells", [])):
                if cell.get("cell_type") != "code":
                    continue
                source = cell.get("source", [])
                code = (source if isinstance(source, str) else "".join(source)).encode("utf-8")
                rows, status, _ = extract_comments("cell." + extension, code)
                for row in rows:
                    row["source_unit"] = "cell:" + str(index)
                all_rows.extend(rows)
                statuses.append(status)
            return all_rows, "parsed_with_errors" if any(s != "parsed" for s in statuses) else "parsed", "notebook:" + lang
        except Exception as e:
            return [], "notebook_failed:" + type(e).__name__, ""
    language = language_for(path, data)
    if not language:
        return [], "unmapped_language", ""
    from tree_sitter_language_pack import get_parser
    try:
        parser = get_parser(language)
    except Exception as e:
        return [], "unsupported_parser:" + type(e).__name__, language
    # Tree-sitter byte locations refer to original source bytes. No transcoding here.
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        return [], "non_utf8_source", language
    if b"\r" in data and b"\n" not in data:
        return [], "cr_only_source_raw_retained", language
    if language == "latex":
        # TeX \verb is not recognized by this grammar: a small escaped-character
        # scanner avoids falsely treating percent signs inside literal text as comments.
        rows, index = [], 0
        while index < len(data):
            if data[index:index + 1] == b"\\":
                verb = re.match(rb"\\(?:verb\*?|lstinline(?:\[[^\]]*\])?|mintinline\{[^}]*\})([^A-Za-z\s{])", data[index:])
                environment = re.match(rb"\\begin\{(verbatim\*?|Verbatim|lstlisting|minted)\}", data[index:])
                url_command = re.match(rb"\\(?:url|nolinkurl|path|href)\{", data[index:])
                if verb:
                    start = index + verb.end()
                    end = data.find(verb.group(1), start)
                    newline = data.find(b"\n", start)
                    index = (end + 1) if end >= 0 and (newline < 0 or end < newline) else (newline + 1 if newline >= 0 else len(data))
                elif environment:
                    marker = b"\\end{" + environment.group(1) + b"}"
                    end = data.find(marker, index + environment.end())
                    index = end + len(marker) if end >= 0 else len(data)
                elif url_command:
                    index += url_command.end()
                    depth = 1
                    while index < len(data) and depth:
                        if data[index:index + 1] == b"\\":
                            index += 2
                            continue
                        depth += (data[index:index + 1] == b"{") - (data[index:index + 1] == b"}")
                        index += 1
                else:
                    index += 2
            elif data[index:index + 1] == b"%":
                end = data.find(b"\n", index)
                if end < 0:
                    end = len(data)
                line = data.count(b"\n", 0, index) + 1
                rows.append(dict(source_unit="", language=language, kind="comment", start_line=line, end_line=line,
                                 start_byte=index, end_byte=end, text=data[index:end].decode(), parser_has_errors=0))
                index = end
            else:
                index += 1
        return rows, "parsed_lexical_tex", language
    tree = parser.parse(data)
    rows, stack = [], [tree.root_node]
    while stack:
        node = stack.pop()
        kind = None
        if language == "latex" and node.type in {"verbatim_environment", "listing_environment", "minted_environment", "verb_command"}:
            continue
        if node.type in {"comment", "Comment", "line_comment", "block_comment", "bracket_comment",
                         "preproc_comment", "documentation_comment", "doc_comment", "multiline_comment", "html_comment"} or (language == "sql" and node.type == "marginalia"):
            kind = "comment"
        elif language == "scss" and node.type == "js_comment":
            kind = "comment"
        if kind:
            rows.append({"source_unit": "", "language": language, "kind": kind,
                         "start_line": node.start_point.row + 1,
                         "end_line": node.end_point.row + (1 if node.end_point.column else 0),
                         "start_byte": node.start_byte, "end_byte": node.end_byte,
                         "text": data[node.start_byte:node.end_byte].decode("utf-8"),
                         "parser_has_errors": int(tree.root_node.has_error)})
            # Emit the outer comment once, rather than nested syntax within it.
        else:
            stack.extend(reversed(node.children))
    status = "parsed_with_errors" if tree.root_node.has_error else "parsed"
    if language == "python":
        try:
            module = ast.parse(data.decode("utf-8-sig"))
            starts, offset = [], 0
            for line in data.splitlines(keepends=True):
                starts.append(offset)
                offset += len(line)
            for owner in ast.walk(module):
                if not isinstance(owner, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) or not owner.body:
                    continue
                expr = owner.body[0]
                if not isinstance(expr, ast.Expr) or not isinstance(expr.value, ast.Constant) or not isinstance(expr.value.value, str):
                    continue
                start = starts[expr.lineno - 1] + expr.col_offset
                end = starts[expr.end_lineno - 1] + expr.end_col_offset
                if data.startswith(b"\xef\xbb\xbf"):
                    start += 3 if expr.lineno == 1 else 0
                    end += 3 if expr.end_lineno == 1 else 0
                rows.append(dict(source_unit="", language=language, kind="docstring", start_line=expr.lineno,
                                 end_line=expr.end_lineno, start_byte=start, end_byte=end,
                                 text=data[start:end].decode("utf-8"), parser_has_errors=int(tree.root_node.has_error)))
        except (SyntaxError, ValueError):
            status = "parsed_with_errors:docstrings_unavailable"
    if language in {"html", "vue", "svelte"}:
        nodes = [tree.root_node]
        while nodes:
            node = nodes.pop()
            if node.type in {"script_element", "style_element"}:
                body = next((child for child in node.children if child.type == "raw_text"), None)
                tag = next((child for child in node.children if child.type == "start_tag"), None)
                if body is not None and tag is not None:
                    header = data[tag.start_byte:tag.end_byte].decode("utf-8").lower()
                    script = node.type == "script_element"
                    attributes = {m.group(1): m.group(2).strip("\"'") for m in
                                  re.finditer(r'(lang|type)\s*=\s*("[^"]*"|\x27[^\x27]*\x27|[^\s>]+)', header)}
                    lang = attributes.get("lang", "")
                    mime = attributes.get("type", "")
                    if script and (mime not in {"", "module", "text/javascript", "application/javascript", "text/ecmascript", "application/ecmascript", "application/x-javascript"} or
                                   lang not in {"", "js", "javascript", "ts", "typescript", "jsx", "tsx"}):
                        continue
                    ext = "tsx" if lang == "tsx" else "ts" if lang in {"ts", "typescript"} else "js"
                    if not script:
                        if lang not in {"", "css", "scss"}:
                            status = "parsed:embedded_style_language_unmapped"
                            continue
                        ext = "scss" if lang == "scss" else "css"
                    embedded, embedded_status, _ = extract_comments("embedded." + ext, data[body.start_byte:body.end_byte])
                    for row in embedded:
                        row["start_byte"] += body.start_byte
                        row["end_byte"] += body.start_byte
                        row["start_line"] += body.start_point.row
                        row["end_line"] += body.start_point.row
                        row["parser_has_errors"] = int(bool(row["parser_has_errors"] or tree.root_node.has_error))
                    rows.extend(embedded)
                    if embedded_status != "parsed":
                        status = "parsed_with_errors:embedded_language"
            nodes.extend(node.children)
    rows.sort(key=lambda r: (r["start_byte"], r["end_byte"]))
    return rows, status, language


def extract_documents(path, data, reasons):
    """Yield document units; failures are explicit in files.csv, original bytes retained."""
    ext = PurePosixPath(path).suffix.lower()
    if ext == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        if len(reader.pages) > 10000:
            raise ValueError("document_page_limit_raw_retained")
        return [("pdf_page", str(i + 1), page.extract_text() or "", "text_extracted", "pdf")
                for i, page in enumerate(reader.pages)]
    if ext == ".docx":
        from docx import Document
        from docx.oxml.ns import qn
        extras = []
        def paragraph_text(paragraph):
            text = []
            for node in paragraph.iter():
                if node.tag == qn("w:t"):
                    text.append(node.text or "")
                elif node.tag == qn("w:tab"):
                    text.append("\t")
                elif node.tag in {qn("w:br"), qn("w:cr")}:
                    text.append("\n")
            return "".join(text)
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            if sum(item.file_size for item in archive.infolist()) > 128 * 1024**2:
                raise ValueError("document_expansion_limit_raw_retained")
            from lxml import etree
            parser = etree.XMLParser(resolve_entities=False, no_network=True)
            for name in ("word/footnotes.xml", "word/endnotes.xml", "word/comments.xml"):
                if name in archive.namelist():
                    root = etree.fromstring(archive.read(name), parser)
                    text = "\n".join(paragraph_text(p) for p in root.iter(qn("w:p")))
                    extras.append(("docx_extra_part", name, text, "text_extracted", "docx"))
        d = Document(io.BytesIO(data))
        # XML text nodes avoid duplicate text from python-docx's itertext overrides.
        parts = []
        for element in d.element.body:
            if element.tag in {qn("w:p"), qn("w:tbl")}:
                parts.append("\n".join(paragraph_text(p)
                                       for p in element.iter(qn("w:p"))))
        rows = [("docx_body", "", "\n".join(parts), "text_extracted", "docx")]
        seen = set()
        for section in d.sections:
            for item in (section.header, section.first_page_header, section.even_page_header,
                         section.footer, section.first_page_footer, section.even_page_footer):
                if item.is_linked_to_previous:
                    continue
                part_name = str(item.part.partname)
                if part_name not in seen:
                    text = "\n".join(paragraph_text(p) for p in item._element.iter(qn("w:p")))
                    rows.append(("docx_header_footer", part_name, text, "text_extracted", "docx"))
                    seen.add(part_name)
        return rows + extras
    if ext == ".ipynb":
        book = json.loads(data)
        return [("notebook_markdown", str(i), "".join(cell.get("source", [])), "text_extracted", "utf-8")
                for i, cell in enumerate(book.get("cells", [])) if cell.get("cell_type") == "markdown"]
    if ext in {".doc", ".odt", ".rtf"}:
        raise ValueError("unsupported_document_format")
    text, encoding = decode_text(data)
    # A .py inside docs/ remains source code; don't call its entire code documentation.
    if language_for(path, data) and ext not in {".html", ".htm", ".tex"} and "document_directory" in reasons and len(reasons) == 1:
        return []
    return [("readme" if PurePosixPath(path).name.lower().startswith("readme") else "text_document",
             "", text, "text_extracted", encoding)]


def parse_worker(connection):
    if sys.platform == "linux":
        resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    while True:
        try:
            request = connection.recv()
        except EOFError:
            break
        if request is None:
            break
        path, data, reasons = request
        try:
            _, encoding = decode_text(data)
        except Exception:
            encoding = "binary_or_unrecognized"
        try:
            comments, status, language = extract_comments(path, data)
        except Exception as e:
            comments, status, language = [], "failed:" + type(e).__name__, language_for(path, data)
        docs, doc_status = [], "not_document_candidate"
        if reasons:
            try:
                docs = extract_documents(path, data, reasons)
                doc_status = "extracted" if docs else "no_document_units"
            except Exception as e:
                doc_status = "failed:" + type(e).__name__ + ":" + str(e)[:300]
        if sum(len(r["text"]) for r in comments) + sum(len(r[2]) for r in docs) > 128 * 1024**2:
            comments, docs, status, doc_status = [], [], "parse_output_limit_raw_retained", "parse_output_limit_raw_retained"
        connection.send((comments, status, language, docs, doc_status, encoding))
    connection.close()


class Parsers:
    """A reusable child process: malformed/slow parsers cannot stall the collection."""
    def __init__(self, timeout=60):
        self.timeout = timeout
        self.connection = self.process = None

    def parse(self, path, data, reasons):
        if self.process is None:
            context = multiprocessing.get_context("spawn")
            self.connection, child = context.Pipe()
            self.process = context.Process(target=parse_worker, args=(child,), daemon=True)
            self.process.start()
            child.close()
        try:
            self.connection.send((path, data, reasons))
            if not self.connection.poll(self.timeout):
                raise TimeoutError("parse_timeout_raw_retained")
            return self.connection.recv()
        except (EOFError, BrokenPipeError, TimeoutError, ConnectionResetError) as e:
            self.close()
            status = "parse_timeout_raw_retained" if isinstance(e, TimeoutError) else "parser_crashed_raw_retained"
            return [], status, language_for(path, data), [], status, "not_decoded"

    def close(self):
        if self.process is not None:
            if self.process.is_alive():
                self.process.terminate()
            self.process.join(timeout=5)
            if self.process.is_alive():
                self.process.kill()
                self.process.join()
            self.connection.close()
            self.process = self.connection = None


def commit_row(repository, oid, raw):
    header, sep, message = raw.partition(b"\n\n")
    if not sep:
        raise ValueError("Malformed commit")
    values = {}
    for line in header.splitlines():
        if not line.startswith(b" "):
            k, _, v = line.partition(b" ")
            values.setdefault(k, []).append(v)
    row = {"repository": repository, "commit": oid,
           "tree": values[b"tree"][0].decode("ascii"),
           "parents_json": json.dumps([p.decode("ascii") for p in values.get(b"parent", [])]),
           "encoding": values.get(b"encoding", [b"utf-8"])[0].decode("ascii", "replace"),
           "raw_object_base64": base64.b64encode(raw).decode("ascii")}
    for who in ("author", "committer"):
        value = values[who.encode()][0]
        m = re.fullmatch(rb"(.*) <([^>]*)> (-?\d+) ([+-]\d{4})", value)
        if not m:
            raise ValueError("Malformed commit identity")
        for suffix, v in zip(("name", "email", "timestamp", "timezone"), m.groups()):
            row[who + "_" + suffix] = v.decode("utf-8", "replace")
    try:
        row["message"] = message.decode(row["encoding"])
    except (UnicodeDecodeError, LookupError):
        row["message"] = message.decode("utf-8", "replace")
    return row


def verify_export(folder):
    manifest = json.loads((folder / "manifest.json").read_text())
    for name, info in manifest["exports"].items():
        path = folder / name
        if sha256(path) != info["sha256"]:
            raise ValueError("Checksum mismatch: " + name)
        with gzip.open(path, "rt", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if reader.fieldnames != SCHEMAS[name]:
                raise ValueError("Unexpected CSV schema: " + name)
            count = 0
            for row in reader:
                if None in row or any(v is None for v in row.values()):
                    raise ValueError("Invalid CSV row: " + name)
                if row["repository"] != manifest["repository"]:
                    raise ValueError("Repository reference mismatch: " + name)
                if "snapshot_commit" in row and row["snapshot_commit"] != manifest["snapshot_commit"]:
                    raise ValueError("Snapshot reference mismatch: " + name)
                count += 1
            if count != info["rows"]:
                raise ValueError("CSV row count mismatch: " + name)
    algorithm = manifest["git_object_format"]
    checked, files, roster = {}, {}, []
    comment_count = document_count = 0
    with gzip.open(folder / "files.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            identity = (row["path_bytes_base64"], row["object_id"])
            if identity in files:
                raise ValueError("Duplicate tracked file")
            files[identity] = row
            path_bytes = base64.b64decode(row["path_bytes_base64"], validate=True)
            kind = "commit" if row["mode"] == "160000" else "blob"
            roster.append(f'{row["mode"]} {kind} {row["object_id"]}\t'.encode() + path_bytes)
            if base64.b64decode(row["path_bytes_base64"], validate=True).decode("utf-8", "replace") != row["path"]:
                raise ValueError("File path mismatch")
            comment_count += int(row["comment_count"])
            document_count += int(row["document_count"])
            if row["mode"] != "160000" and not all(row[k] for k in ("raw_blob", "sha256", "size_bytes", "object_id")):
                raise ValueError("Missing raw file metadata: " + row["path"])
            if row["mode"] == "160000":
                continue
            blob_metadata = tuple(row[k] for k in ("raw_blob", "sha256", "size_bytes"))
            if row["object_id"] in checked:
                if checked[row["object_id"]] != blob_metadata:
                    raise ValueError("Inconsistent repeated blob metadata")
                continue
            if row["raw_blob"] != "blobs/" + row["object_id"] + ".gz":
                raise ValueError("Invalid raw blob location")
            blob = folder / row["raw_blob"]
            h, git_hash = hashlib.sha256(), hashlib.new(algorithm)
            git_hash.update(f'blob {row["size_bytes"]}\0'.encode())
            size = 0
            with gzip.open(blob, "rb") as source:
                for block in iter(lambda: source.read(1024 * 1024), b""):
                    h.update(block)
                    git_hash.update(block)
                    size += len(block)
            if size != int(row["size_bytes"]) or h.hexdigest() != row["sha256"] or git_hash.hexdigest() != row["object_id"]:
                raise ValueError("Raw file verification failed: " + row["path"])
            checked[row["object_id"]] = blob_metadata
    if hashlib.sha256(b"\0".join(roster) + b"\0").hexdigest() != manifest["expected_file_roster_sha256"]:
        raise ValueError("Tracked file inventory differs from original Git tree")
    if comment_count != manifest["exports"]["comments.csv.gz"]["rows"] or document_count != manifest["exports"]["documents.csv.gz"]["rows"]:
        raise ValueError("Extracted row counts disagree with file inventory")
    previous, raw = None, None
    with gzip.open(folder / "comments.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            identity = (row["path_bytes_base64"], row["object_id"])
            file = files.get(identity)
            if file is None:
                raise ValueError("Comment references absent source file")
            if identity != previous:
                with gzip.open(folder / file["raw_blob"], "rb") as source:
                    raw = source.read()
                previous = identity
            data = raw
            if row["source_unit"]:
                cell = json.loads(raw)["cells"][int(row["source_unit"].removeprefix("cell:"))]
                data = "".join(cell["source"]).encode()
            start, end = int(row["start_byte"]), int(row["end_byte"])
            if not (0 <= start < end <= len(data)) or data[start:end].decode("utf-8") != row["text"]:
                raise ValueError("Comment does not match original source bytes")
            if int(row["start_line"]) != data.count(b"\n", 0, start) + 1:
                raise ValueError("Comment line location mismatch")
    with gzip.open(folder / "documents.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if (row["path_bytes_base64"], row["object_id"]) not in files:
                raise ValueError("Document references absent source file")
    commit_ids, parents = set(), set()
    with gzip.open(folder / "commits.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            raw = base64.b64decode(row["raw_object_base64"], validate=True)
            oid = hashlib.new(algorithm, f"commit {len(raw)}\0".encode() + raw).hexdigest()
            if oid != row["commit"]:
                raise ValueError("Commit verification failed: " + row["commit"])
            if oid in commit_ids:
                raise ValueError("Duplicate commit in export")
            commit_ids.add(oid)
            parents.update(json.loads(row["parents_json"]))
            expected_row = commit_row(manifest["repository"], oid, raw)
            if row != {k: str(v) for k, v in expected_row.items()}:
                raise ValueError("Commit fields differ from raw Git object")
    if hashlib.sha256(("\n".join(sorted(commit_ids)) + "\n").encode()).hexdigest() != manifest["expected_commit_ids_sha256"]:
        raise ValueError("Commit inventory differs from original Git history")
    if not parents.issubset(commit_ids) or manifest["snapshot_commit"] not in commit_ids:
        raise ValueError("Commit ancestry or snapshot is missing")
    with gzip.open(folder / "refs.csv.gz", "rt", encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row["object_type"] == "commit" and row["object_id"] not in commit_ids:
                raise ValueError("Ref points to missing commit")
    if manifest["exports"]["commits.csv.gz"]["rows"] != manifest["expected_commits"]:
        raise ValueError("Missing commits")
    if manifest["exports"]["files.csv.gz"]["rows"] != manifest["expected_files"]:
        raise ValueError("Missing tracked files")
    return manifest


def collect(repository, url, output, scratch, **kwargs):
    output = Path(output).resolve()
    output.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha256(repository.lower().encode()).hexdigest()[:20]
    locks = output / ".locks"
    locks.mkdir(exist_ok=True)
    with (locks / (key + ".lock")).open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return _collect(repository, url, output, scratch, **kwargs)


def _collect(repository, url, output, scratch, *, allow_local=False, max_parse_bytes=32 * 1024 * 1024,
             clone_timeout=3600, max_repo_bytes=20 * 1024**3, disk_floor=5 * 1024**3, parse_timeout=60):
    if not allow_local and not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+(?:\.git)?", url):
        raise ValueError("Collection accepts explicit HTTPS GitHub repositories")
    key = hashlib.sha256(repository.lower().encode()).hexdigest()[:20]
    output, scratch = Path(output).resolve(), Path(scratch).resolve()
    output.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    final = output / key
    if final.exists():
        prior = json.loads((final / "manifest.json").read_text())
        if prior["repository"] != repository or prior["source_url"] != url:
            raise ValueError("Existing export has different source")
        if prior["collector_sha256"] != sha256(Path(__file__)) or prior["max_parse_bytes"] != max_parse_bytes or prior["parse_timeout"] != parse_timeout:
            raise ValueError("Collector/settings changed; use a new output run directory")
        return {"status": "already_exported", "path": str(final)}
    for previous in scratch.glob("study-clone-*/owner.json"):
        owner = json.loads(previous.read_text())
        if owner.get("repository") == repository and owner.get("source_url") == url:
            raise ValueError("Prior incomplete attempt retained at " + str(previous.parent) + "; inspect it before retrying")
    if min(shutil.disk_usage(scratch).free, shutil.disk_usage(output).free) < disk_floor:
        raise ValueError("Insufficient free space for collection")
    work = Path(tempfile.mkdtemp(prefix="study-clone-", dir=scratch))
    stage = Path(tempfile.mkdtemp(prefix=".partial-" + key + "-", dir=output))
    clone = work / "repository.git"
    started = now()
    dump(work / "owner.json", {"repository": repository, "source_url": url, "stage": str(stage)})
    try:
        run_git(None, "-c", "init.templateDir=", "clone", "--bare", "--no-hardlinks", "--", url,
                str(clone), timeout=clone_timeout, monitored_folder=clone, max_bytes=max_repo_bytes, disk_floor=disk_floor)
        if folder_bytes(clone) > max_repo_bytes:
            raise ValueError("Clone exceeds size budget")
        if run_git(clone, "rev-parse", "--is-shallow-repository").strip() != b"false":
            raise ValueError("Shallow history is not acceptable")
        snapshot = run_git(clone, "rev-parse", "HEAD^{commit}").strip().decode("ascii")
        branch = run_git(clone, "symbolic-ref", "HEAD").strip().decode("utf-8", "replace")
        object_format = run_git(clone, "rev-parse", "--show-object-format").strip().decode()
        commits = run_git(clone, "rev-list", "--all").splitlines()
        tree = [record for record in run_git(clone, "ls-tree", "-r", "-z", snapshot).split(b"\0") if record]
        counts = {name: 0 for name in SCHEMAS}
        coverage = {}
        objects = Objects(clone)
        parsers = Parsers(parse_timeout)
        blobs = {}
        raw_budget = 0
        budget = ExportBudget(stage, max_repo_bytes, disk_floor)
        (stage / "blobs").mkdir()
        try:
            with ExitStack() as stack:
                writers = {}
                for name, columns in SCHEMAS.items():
                    raw_file = stack.enter_context((stage / name).open("wb"))
                    compressed = stack.enter_context(gzip.GzipFile(fileobj=budget.wrap(raw_file), mode="wb"))
                    f = stack.enter_context(io.TextIOWrapper(compressed, encoding="utf-8", newline=""))
                    writers[name] = csv.DictWriter(f, fieldnames=columns)
                    writers[name].writeheader()
                def emit(name, row):
                    writers[name].writerow(row)
                    counts[name] += 1
                    budget.check_space()
                refs = run_git(clone, "for-each-ref", "--format=%(refname)%09%(objectname)%09%(objecttype)%09%(*objectname)")
                for line in refs.decode("utf-8", "replace").splitlines():
                    ref, oid, kind, peeled = line.split("\t")
                    emit("refs.csv.gz", dict(repository=repository, ref=ref, object_id=oid, object_type=kind, peeled_object_id=peeled))
                for commit in commits:
                    oid = commit.decode("ascii")
                    kind, _, raw = objects.read(oid, size_limit=max_repo_bytes)
                    if kind != "commit":
                        raise ValueError("Unexpected non-commit")
                    emit("commits.csv.gz", commit_row(repository, oid, raw))
                for record in tree:
                    metadata, path_bytes = record.split(b"\t", 1)
                    mode, kind, oid = metadata.decode("ascii").split()
                    path = path_bytes.decode("utf-8", "replace")
                    common = dict(repository=repository, snapshot_commit=snapshot, path=path,
                                  path_bytes_base64=base64.b64encode(path_bytes).decode(), object_id=oid)
                    row = dict(common, mode=mode,
                               size_bytes="", sha256="", raw_blob="", language="", document_reasons_json="[]",
                               comment_status="not_regular_file", comment_count=0, document_status="not_regular_file",
                               document_count=0, encoding="")
                    if kind == "blob":
                        budget.check_space()
                        if oid not in blobs:
                            raw_path = stage / "blobs" / (oid + ".gz")
                            with raw_path.open("wb") as raw_file:
                                with gzip.GzipFile(fileobj=budget.wrap(raw_file), mode="wb") as destination:
                                    hashing = HashingWriter(destination)
                                    _, size, _ = objects.read(oid, hashing, size_limit=max_repo_bytes - raw_budget)
                            blobs[oid] = (size, hashing.digest.hexdigest(), "blobs/" + oid + ".gz")
                            raw_budget += size
                            if raw_budget > max_repo_bytes:
                                raise ValueError("Snapshot exceeds raw size budget; clone retained")
                        size, digest, raw_name = blobs[oid]
                        row.update(size_bytes=size, sha256=digest, raw_blob=raw_name)
                        reasons = document_reasons(path)
                        row["document_reasons_json"] = json.dumps(reasons)
                        if mode == "120000":
                            row.update(comment_status="symlink_not_followed", document_status="symlink_not_followed")
                        elif size > max_parse_bytes:
                            row.update(comment_status="parse_size_limit_raw_retained", document_status="parse_size_limit_raw_retained")
                        else:
                            with gzip.open(stage / raw_name, "rb") as source:
                                data = source.read()
                            if not language_for(path, data) and not reasons:
                                comments, status, language, docs, doc_status = [], "unmapped_language", "", [], "not_document_candidate"
                                row["encoding"] = "not_decoded"
                            else:
                                comments, status, language, docs, doc_status, row["encoding"] = parsers.parse(path, data, reasons)
                            row.update(language=language, comment_status=status, comment_count=len(comments))
                            for comment in comments:
                                emit("comments.csv.gz", dict(common, **comment))
                            row.update(document_status=doc_status, document_count=len(docs))
                            for doc_kind, unit, text, doc_unit_status, encoding in docs:
                                if not text.strip():
                                    doc_unit_status = "no_extractable_text"
                                emit("documents.csv.gz", dict(common, kind=doc_kind, unit=unit,
                                     detection_reasons_json=json.dumps(reasons), text=text,
                                     extraction_status=doc_unit_status, encoding=encoding))
                    elif kind == "commit":
                        row.update(comment_status="submodule_not_fetched", document_status="submodule_not_fetched")
                    for category in ("comment_status", "document_status"):
                        k = category + ":" + row[category]
                        coverage[k] = coverage.get(k, 0) + 1
                    emit("files.csv.gz", row)
        finally:
            parsers.close()
            objects.close()
        packages = {name: importlib.metadata.version(name) for name in
                    ("tree-sitter-language-pack", "tree-sitter", "charset-normalizer", "pypdf", "python-docx")}
        manifest = dict(schema_version=VERSION, repository=repository, source_url=url, snapshot_commit=snapshot,
                        default_branch_ref=branch, git_object_format=object_format, started_at=started, exported_at=now(),
                        expected_commits=len(commits), expected_files=len(tree), unique_snapshot_blobs=len(blobs),
                        expected_commit_ids_sha256=hashlib.sha256(b"\n".join(sorted(commits)) + b"\n").hexdigest(),
                        expected_file_roster_sha256=hashlib.sha256(b"\0".join(tree) + b"\0").hexdigest(),
                        coverage=coverage, packages=packages, python=sys.version, git_version=run_git(None, "--version").decode().strip(),
                        collector_sha256=sha256(Path(__file__)), verification="disabled_by_user", max_parse_bytes=max_parse_bytes,
                        max_repo_bytes=max_repo_bytes, disk_floor=disk_floor, parse_timeout=parse_timeout,
                        scope={"history": "All commits reachable from fetched branches/tags; exact raw commit objects retained",
                               "files": "Default-branch HEAD; every tracked blob retained losslessly",
                               "comments": "Mapped language parsers and Python docstrings; gaps in files.csv",
                               "documents": "Filename/extension/directory candidates; extraction gaps in files.csv",
                               "excluded": ["GitHub issue/PR discussions", "Historical file versions and commit diffs",
                                            "Submodule contents", "LFS object payloads", "OCR"]},
                        exports={name: {"rows": counts[name], "sha256": sha256(stage / name)} for name in SCHEMAS})
        dump(stage / "manifest.json", manifest)
        budget.check_space(force=True)
        if folder_bytes(stage) > max_repo_bytes:
            raise ValueError("Export storage budget reached; clone retained")
        sync_export(stage)
        # Atomic publication is on the output filesystem; scratch may be elsewhere.
        os.rename(stage, final)
        directory = os.open(final.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
        shutil.rmtree(work)  # Only the exact temporary directory created by this call.
        return {"status": "exported_clone_deleted", "path": str(final), "counts": counts, "coverage": coverage}
    except BaseException as e:
        dump(work / "failure.json", {"repository": repository, "at": now(), "error": str(e),
                                     "clone_retained": str(clone), "partial_export": str(stage)})
        raise


def write_table(path, rows, fields):
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def prepare(root, destination):
    root, destination = Path(root), Path(destination)
    destination.mkdir(parents=True, exist_ok=False)
    projects, memberships, unresolved = {}, [], []
    sources = [root / "datasets/oss_project_dataset/oss_project_dataset.csv", root / "datasets/sdg_dataset/sdg_dataset.csv"]
    for index, source in enumerate(sources):
        with source.open(encoding="utf-8-sig", newline="") as f:
            for line, row in enumerate(csv.DictReader(f), 2):
                repos = [row["repository"]] if index == 0 else json.loads(row["github_repositories_json"])
                if not repos:
                    unresolved.append(dict(dataset="dpga", source_line=line, project_id=row["project_id"],
                                           source_url=row["source_url"], other_sources_json=row["other_source_urls_json"], reason="no_explicit_repository"))
                for repo in repos:
                    repo = repo.lower().strip().removesuffix(".git")
                    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
                        raise ValueError("Invalid repository key: " + repo)
                    priority = (0 if index == 0 and json.loads(row["sdg_ids_json"]) else 1 if index == 1 else 2)
                    if repo not in projects:
                        projects[repo] = dict(repository=repo, url="https://github.com/" + repo + ".git", priority=priority)
                    projects[repo]["priority"] = min(priority, projects[repo]["priority"])
                    memberships.append(dict(repository=repo, dataset="huang" if index == 0 else "dpga",
                                            source_line=line, project_id=row.get("project_id", ""), original_row_json=json.dumps(row, ensure_ascii=False)))
    write_table(destination / "queue.csv", sorted(projects.values(), key=lambda r: (r["priority"], r["repository"])), ["repository", "url", "priority"])
    write_table(destination / "memberships.csv", memberships, ["repository", "dataset", "source_line", "project_id", "original_row_json"])
    write_table(destination / "unresolved.csv", unresolved, ["dataset", "source_line", "project_id", "source_url", "other_sources_json", "reason"])
    dump(destination / "sources.json", {"created_at": now(), "repositories": len(projects), "memberships": len(memberships),
                                        "unresolved_products": len(unresolved), "sources": [{"path": str(p), "sha256": sha256(p)} for p in sources]})
    return {"repositories": len(projects), "memberships": len(memberships), "unresolved_products": len(unresolved)}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare")
    prep.add_argument("--root", required=True)
    prep.add_argument("--destination", required=True)
    single = sub.add_parser("collect")
    single.add_argument("--repository", required=True)
    single.add_argument("--url", required=True)
    single.add_argument("--output", required=True)
    single.add_argument("--scratch", required=True)
    single.add_argument("--allow-local", action="store_true", help="Only for trusted local test fixtures")
    single.add_argument("--max-parse-mib", type=int, default=32)
    single.add_argument("--clone-timeout", type=int, default=3600)
    single.add_argument("--max-repo-gib", type=int, default=20)
    single.add_argument("--disk-floor-gib", type=int, default=5)
    single.add_argument("--parse-timeout", type=int, default=60)
    verify = sub.add_parser("verify")
    verify.add_argument("folder")
    batch = sub.add_parser("batch")
    batch.add_argument("--queue", required=True)
    batch.add_argument("--output", required=True)
    batch.add_argument("--scratch", required=True)
    batch.add_argument("--limit", type=int, default=0)
    args = p.parse_args()
    if args.action == "prepare":
        result = prepare(args.root, args.destination)
    elif args.action == "verify":
        m = verify_export(Path(args.folder))
        result = {"status": "verified", "repository": m["repository"], "exports": m["exports"]}
    elif args.action == "collect":
        result = collect(args.repository, args.url, args.output, args.scratch, allow_local=args.allow_local,
                         max_parse_bytes=args.max_parse_mib * 1024 * 1024, clone_timeout=args.clone_timeout,
                         max_repo_bytes=args.max_repo_gib * 1024**3, disk_floor=args.disk_floor_gib * 1024**3,
                         parse_timeout=args.parse_timeout)
    else:
        failed, completed = 0, 0
        with open(args.queue, encoding="utf-8", newline="") as f:
            for row in csv.DictReader(f):
                if args.limit and completed + failed >= args.limit:
                    break
                try:
                    r = collect(row["repository"], row["url"], args.output, args.scratch)
                    completed += 1
                except Exception as e:
                    failed += 1
                    r = {"status": "failed", "error": str(e)}
                print(json.dumps(dict(repository=row["repository"], at=now(), **r)), flush=True)
        result = {"completed": completed, "failed": failed}
    print(json.dumps(result, ensure_ascii=False))
    if args.action == "batch" and result["failed"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
