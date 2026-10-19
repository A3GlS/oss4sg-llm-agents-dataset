"""Meaningful fixture tests, including export corruption and failure cleanup."""
import base64
import csv
import gzip
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import collect as c


def table(folder, name):
    with gzip.open(Path(folder) / name, "rt", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


class BudgetTests(unittest.TestCase):
    def test_compressed_write_budget_including_gzip_trailer(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "out.gz"
            budget = c.ExportBudget(Path(d), 24, 0)
            with path.open("wb") as handle:
                with self.assertRaisesRegex(ValueError, "storage budget"):
                    with gzip.GzipFile(fileobj=budget.wrap(handle), mode="wb") as zipped:
                        zipped.write(bytes(range(256)))
            self.assertLessEqual(path.stat().st_size, 24)

    def test_free_space_throttled_but_final_check_forced(self):
        budget = c.ExportBudget(Path("."), 100, 50)
        with patch.object(c.time, "monotonic", return_value=10), patch.object(c.shutil, "disk_usage") as disk:
            disk.return_value.free = 100
            for _ in range(1000):
                budget.check_space()
            self.assertEqual(disk.call_count, 1)
            disk.return_value.free = 0
            with self.assertRaisesRegex(ValueError, "free-space"):
                budget.check_space(force=True)


class ParserTests(unittest.TestCase):
    def test_python_comments_docstrings_and_false_strings(self):
        code = b'"""Module description."""\n# module comment\ndef f():\n    """Function description."""\n    url = "https://host/#not_a_comment"\n    arbitrary = "not a docstring"\n    return url # inline comment\nif True:\n    "not a docstring either"\n'
        rows, status, _ = c.extract_comments("src/a.py", code)
        self.assertEqual(status, "parsed")
        self.assertEqual([r["text"] for r in rows], ['"""Module description."""', '# module comment',
                                                                  '"""Function description."""', '# inline comment'])
        for row in rows:
            self.assertEqual(code[row["start_byte"]:row["end_byte"]].decode(), row["text"])
        self.assertEqual(rows[-1]["start_line"], 7)

    def test_js_ts_cpp_block_and_inline(self):
        for name, code in [("a.js", b'const x="https://host"; // real\n/* block\n comment */\n'),
                           ("a.ts", b'const x: string="/* false */"; // real\n/* block\n comment */\n'),
                           ("a.cpp", b'const char *x="// false"; // real\n/* block\n comment */\n')]:
            with self.subTest(name=name):
                rows, status, _ = c.extract_comments(name, code)
                self.assertEqual(status, "parsed")
                self.assertEqual([r["text"] for r in rows], ["// real", "/* block\n comment */"])

    def test_unicode_crlf_locations(self):
        data = 'x="é"\r\n# здравствуйте\r\n'.encode()
        rows, status, _ = c.extract_comments("a.py", data)
        self.assertEqual(status, "parsed")
        self.assertEqual(rows[0]["text"], "# здравствуйте\r")
        self.assertEqual(rows[0]["start_line"], 2)
        self.assertEqual(data[rows[0]["start_byte"]:rows[0]["end_byte"]].decode(), rows[0]["text"])

    def test_parenthesized_concatenated_docstrings_and_non_docstrings(self):
        rows, status, _ = c.extract_comments("a.py", b'("module " "doc")\ndef f():\n    ("function " "doc")\ndef g():\n    b"not doc"\ndef h():\n    f"not doc"\n')
        self.assertEqual(status, "parsed")
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["kind"] == "docstring" for r in rows))

    def test_embedded_js_css_and_sql(self):
        for name in ("page.html", "component.vue", "component.svelte"):
            code = b'<script lang="ts">let x: number=1; // script comment\n</script><style>/* css comment */a{color:red}</style><!-- html comment -->'
            rows, status, _ = c.extract_comments(name, code)
            self.assertEqual(status, "parsed")
            self.assertEqual([r["text"] for r in rows], ["// script comment", "/* css comment */", "<!-- html comment -->"])
            for r in rows:
                self.assertEqual(code[r["start_byte"]:r["end_byte"]].decode(), r["text"])
        rows, status, _ = c.extract_comments("q.sql", b'-- line\n/* block */\nSELECT \'/* string */\';')
        self.assertEqual(status, "parsed")
        self.assertEqual([r["text"] for r in rows], ["-- line", "/* block */"])

    def test_latex_verbatim_and_escaped_percent(self):
        code = b'% real\n\\begin{verbatim}\n% false\n\\end{verbatim}\n\\verb|%false| % after verb\n\\% literal percent % last\n'
        rows, status, _ = c.extract_comments("paper.tex", code)
        self.assertEqual(status, "parsed_lexical_tex")
        self.assertEqual([r["text"] for r in rows], ["% real", "% after verb", "% last"])

    def test_xml_scss_and_cmake_comment_nodes(self):
        for path, data, expected in [('a.xml', b'<root><!-- XML comment --></root>', '<!-- XML comment -->'),
                                     ('a.scss', b'// SCSS comment\na{color:red}', '// SCSS comment'),
                                     ('CMakeLists.txt', b'#[[bracket comment]]\nset(A 1)', '#[[bracket comment]]')]:
            rows, status, _ = c.extract_comments(path, data)
            self.assertEqual(status, "parsed")
            self.assertEqual([r["text"] for r in rows], [expected])

    def test_embedded_prose_and_tex_urls_are_not_comments(self):
        rows, _, _ = c.extract_comments("page.html", b'<script type="text/plain">Example // not a code comment</script>')
        self.assertEqual(rows, [])
        rows, _, _ = c.extract_comments("a.tex", b'\\url{https://example.org/a%20b} \\lstinline|% literal| % real\n')
        self.assertEqual([r["text"] for r in rows], ["% real"])

    def test_python_encoding_cookie_does_not_shift_utf8_offsets(self):
        code = '# coding: latin-1\n"é"\n# next\n'.encode()
        rows, _, _ = c.extract_comments("a.py", code)
        doc = next(r for r in rows if r["kind"] == "docstring")
        self.assertEqual(doc["text"], '"é"')

    def test_cr_only_source_is_explicitly_retained_for_reprocessing(self):
        rows, status, _ = c.extract_comments("a.py", b'# comment\r"module doc"\r')
        self.assertEqual(rows, [])
        self.assertEqual(status, "cr_only_source_raw_retained")

    def test_notebook_comments_and_markdown(self):
        data = json.dumps({"metadata": {"language_info": {"name": "python"}}, "cells": [
            {"cell_type": "markdown", "source": ["# Overview\n", "Health project"]},
            {"cell_type": "code", "source": ["# code comment\n", 'x="#string"']}]}).encode()
        rows, status, _ = c.extract_comments("demo.ipynb", data)
        self.assertEqual(status, "parsed")
        self.assertEqual(rows[0]["text"], "# code comment")
        self.assertEqual(rows[0]["source_unit"], "cell:1")
        docs = c.extract_documents("demo.ipynb", data, ["document_extension"])
        self.assertEqual(docs[0][2], "# Overview\nHealth project")

    def test_docs_full_text_encoding_and_candidate_rules(self):
        text = '# Project\nText, "quoted"\n第二行\n'
        docs = c.extract_documents("README.md", text.encode(), c.document_reasons("README.md"))
        self.assertEqual(docs[0][2], text)
        self.assertIn("document_directory", c.document_reasons("docs/getting-started"))
        docs = c.extract_documents("docs/getting-started", "Welcome".encode("utf-16"), ["document_directory"])
        self.assertEqual(docs[0][2], "Welcome")
        self.assertEqual(c.extract_documents("docs/conf.py", b'# config\nx=1', ["document_directory"]), [])
        self.assertEqual(c.document_reasons("assets/logo.png"), [])

    def test_docx_body_table_header_not_duplicated(self):
        from docx import Document
        doc = Document()
        doc.add_paragraph("First paragraph")
        doc.add_table(rows=1, cols=2).cell(0, 0).text = "Table cell"
        doc.add_paragraph("Last paragraph")
        breaks = doc.add_paragraph()
        run = breaks.add_run("clinical")
        run.add_break()
        run.add_text("care")
        run.add_tab()
        run.add_text("equity")
        doc.sections[0].header.paragraphs[0].text = "Header text"
        data = io.BytesIO()
        doc.save(data)
        rows = c.extract_documents("manual.docx", data.getvalue(), ["document_extension"])
        self.assertEqual(rows[0][2].count("First paragraph"), 1)
        self.assertLess(rows[0][2].index("First paragraph"), rows[0][2].index("Table cell"))
        self.assertLess(rows[0][2].index("Table cell"), rows[0][2].index("Last paragraph"))
        self.assertIn("Header text", "\n".join(r[2] for r in rows))
        self.assertIn("clinical\ncare\tequity", rows[0][2])

    def test_pdf_text_and_scanned_placeholder(self):
        from pypdf import PdfWriter
        from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
        writer = PdfWriter()
        page = writer.add_blank_page(width=200, height=200)
        font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                                 NameObject("/BaseFont"): NameObject("/Helvetica")})
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 20 100 Td (Clinic guide) Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
        writer.add_blank_page(width=200, height=200)
        data = io.BytesIO()
        writer.write(data)
        docs = c.extract_documents("guide.pdf", data.getvalue(), ["document_extension"])
        self.assertIn("Clinic guide", docs[0][2])
        self.assertEqual(docs[1][2], "")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "original"
        self.repo.mkdir()
        self.git("init", "-b", "main")
        (self.repo / "README.md").write_text('# Clinic project\nText, "quoted"\n第二行\n')
        (self.repo / "docs").mkdir()
        (self.repo / "docs/manual.txt").write_text("Full manual\nSecond line\n")
        (self.repo / "src.py").write_text('# clinic comment\nx="https://host/#string"\n')
        (self.repo / "unknown.weird").write_bytes(b"Unknown format but retained\n")
        (self.repo / "binary.bin").write_bytes(b"\x00\x01\xff\x02")
        (self.repo / "outside-link").symlink_to(self.root / "outside.txt")
        (self.root / "outside.txt").write_text("Never follow this symlink")
        self.git("add", ".")
        self.git("commit", "-m", 'Initial, "quoted"\n\nFull message\n第二行')
        first = self.git("rev-parse", "HEAD").strip()
        self.git("tag", "-a", "v1", "-m", "Annotated tag")
        self.git("checkout", "-b", "side")
        (self.repo / "side.txt").write_text("Side branch")
        self.git("add", ".")
        self.git("commit", "-m", "Side branch commit")
        self.git("checkout", "main")
        self.git("update-index", "--add", "--cacheinfo", "160000," + first + ",nested-submodule")
        self.git("commit", "-m", "Submodule reference")
        self.output, self.scratch = self.root / "exports", self.root / "scratch"

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), "-c", "user.name=Fixture Author",
                                        "-c", "user.email=fixture@example.org", *args], stderr=subprocess.DEVNULL).decode()

    def collect(self, **kwargs):
        return c.collect("fixture/project", str(self.repo), self.output, self.scratch, allow_local=True, **kwargs)

    def test_complete_history_exact_evidence_and_cleanup(self):
        result = self.collect()
        self.assertEqual(result["status"], "exported_clone_deleted")
        folder = Path(result["path"])
        manifest = c.verify_export(folder)
        expected = set(self.git("rev-list", "--all").splitlines())
        commits = table(folder, "commits.csv.gz")
        self.assertEqual({r["commit"] for r in commits}, expected)
        for row in commits:
            raw = subprocess.check_output(["git", "-C", str(self.repo), "cat-file", "commit", row["commit"]])
            self.assertEqual(base64.b64decode(row["raw_object_base64"]), raw)
        self.assertTrue(any(r["ref"] == "refs/heads/side" for r in table(folder, "refs.csv.gz")))
        self.assertEqual(table(folder, "comments.csv.gz")[0]["text"], "# clinic comment")
        docs = {r["path"]: r["text"] for r in table(folder, "documents.csv.gz")}
        self.assertEqual(docs["README.md"], (self.repo / "README.md").read_text())
        files = {r["path"]: r for r in table(folder, "files.csv.gz")}
        self.assertEqual(files["outside-link"]["comment_status"], "symlink_not_followed")
        self.assertEqual(files["nested-submodule"]["comment_status"], "submodule_not_fetched")
        self.assertEqual(files["unknown.weird"]["comment_status"], "unmapped_language")
        for name in ("binary.bin", "unknown.weird"):
            with gzip.open(folder / files[name]["raw_blob"], "rb") as f:
                self.assertEqual(f.read(), (self.repo / name).read_bytes())
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertTrue((self.repo / ".git").exists())
        self.assertEqual((self.root / "outside.txt").read_text(), "Never follow this symlink")
        self.assertEqual(manifest["expected_commits"], 3)

    def test_export_checks_do_not_recursively_scan_per_row(self):
        original = c.folder_bytes
        with patch.object(c, "folder_bytes", wraps=original) as scans:
            self.collect()
        self.assertEqual(sum(".partial-" in str(call.args[0]) for call in scans.call_args_list), 1)

    def test_sync_failure_retains_clone(self):
        original = c.sync_export
        calls = []
        def failing(folder):
            calls.append(folder)
            if len(calls) == 1:
                raise OSError("postpublication sync failure")
            original(folder)
        with patch.object(c, "sync_export", side_effect=failing):
            with self.assertRaisesRegex(OSError, "postpublication"):
                self.collect()
        self.assertEqual(len(list(self.scratch.glob("study-clone-*/repository.git/HEAD"))), 1)
        self.assertFalse(any(p.is_dir() and not p.name.startswith(".") for p in self.output.iterdir()))

    def test_rename_failure_retains_clone(self):
        with patch.object(c.os, "rename", side_effect=OSError("rename failed")):
            with self.assertRaisesRegex(OSError, "rename failed"):
                self.collect()
        self.assertEqual(len(list(self.scratch.glob("study-clone-*/repository.git/HEAD"))), 1)

    def test_final_size_guard_catches_small_exports_before_publish(self):
        original = c.folder_bytes
        def size(folder):
            return 21 * 1024**3 if ".partial-" in str(folder) else original(folder)
        with patch.object(c, "folder_bytes", side_effect=size):
            with self.assertRaisesRegex(ValueError, "storage budget"):
                self.collect()
        self.assertEqual(len(list(self.scratch.glob("study-clone-*/repository.git/HEAD"))), 1)
        self.assertFalse(any(p.is_dir() and not p.name.startswith(".") for p in self.output.iterdir()))

    def test_repeated_blob_metadata_tampering_rejected(self):
        (self.repo / "duplicate.py").write_bytes((self.repo / "src.py").read_bytes())
        self.git("add", ".")
        self.git("commit", "-m", "Duplicate blob fixture")
        folder = Path(self.collect()["path"])
        rows = table(folder, "files.csv.gz")
        next(row for row in rows if row["path"] == "src.py")["sha256"] = "0" * 64
        with gzip.open(folder / "files.csv.gz", "wt", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=c.SCHEMAS["files.csv.gz"])
            writer.writeheader()
            writer.writerows(rows)
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["exports"]["files.csv.gz"]["sha256"] = c.sha256(folder / "files.csv.gz")
        c.dump(folder / "manifest.json", manifest)
        with self.assertRaisesRegex(ValueError, "repeated blob"):
            c.verify_export(folder)

    def test_successful_restart_reuses_saved_export(self):
        self.collect()
        self.assertEqual(self.collect()["status"], "already_exported")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_corrupt_csv_is_detected(self):
        result = self.collect()
        with (Path(result["path"]) / "comments.csv.gz").open("ab") as f:
            f.write(b"corruption")
        with self.assertRaisesRegex(ValueError, "Checksum mismatch"):
            c.verify_export(Path(result["path"]))

    def test_corrupt_raw_blob_is_detected(self):
        result = self.collect()
        folder = Path(result["path"])
        row = next(r for r in table(folder, "files.csv.gz") if r["path"] == "src.py")
        with gzip.open(folder / row["raw_blob"], "wb") as f:
            f.write(b"Tampered raw evidence")
        with self.assertRaisesRegex(ValueError, "Raw file verification failed"):
            c.verify_export(folder)

    def test_save_failure_keeps_clone_and_partial_exports(self):
        with patch.object(c, "sync_export", side_effect=ValueError("Simulated write failure")):
            with self.assertRaisesRegex(ValueError, "Simulated"):
                self.collect()
        work = list(self.scratch.glob("study-clone-*"))
        self.assertEqual(len(work), 1)
        self.assertTrue((work[0] / "repository.git/HEAD").exists())
        failure = json.loads((work[0] / "failure.json").read_text())
        self.assertTrue(Path(failure["partial_export"]).exists())
        self.assertFalse(any(p.is_dir() and not p.name.startswith(".") for p in self.output.iterdir()))

    def test_parse_size_limit_retains_complete_raw_files(self):
        result = self.collect(max_parse_bytes=10)
        folder = Path(result["path"])
        files = {r["path"]: r for r in table(folder, "files.csv.gz")}
        self.assertEqual(files["src.py"]["comment_status"], "parse_size_limit_raw_retained")
        with gzip.open(folder / files["src.py"]["raw_blob"], "rb") as f:
            self.assertEqual(f.read(), (self.repo / "src.py").read_bytes())

    def test_different_settings_do_not_silently_reuse_export(self):
        self.collect()
        with self.assertRaisesRegex(ValueError, "settings changed"):
            self.collect(max_parse_bytes=10)

    def test_failed_attempt_is_not_automatically_cloned_again(self):
        with patch.object(c, "sync_export", side_effect=ValueError("fail")):
            with self.assertRaises(ValueError):
                self.collect()
        with self.assertRaisesRegex(ValueError, "Prior incomplete attempt"):
            self.collect()
        self.assertEqual(len(list(self.scratch.glob("study-clone-*"))), 1)

    def test_batch_reports_failure_exit_code(self):
        queue = self.root / "queue.csv"
        queue.write_text("repository,url\nfixture/bad,https://invalid.example/repo\n")
        result = subprocess.run([c.sys.executable, str(Path(c.__file__)), "batch", "--queue", str(queue),
                                 "--output", str(self.output), "--scratch", str(self.scratch)], capture_output=True, text=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout.splitlines()[-1])["failed"], 1)

    def test_offline_audit_detects_duplicate_commit_generation(self):
        original = c.commit_row
        first = []
        def duplicate(repository, oid, raw):
            if not first:
                first.append(original(repository, oid, raw))
            return first[0]
        with patch.object(c, "commit_row", side_effect=duplicate):
            result = self.collect()
        with self.assertRaisesRegex(ValueError, "Duplicate commit"):
            c.verify_export(Path(result["path"]))
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_parser_timeout_retains_source_and_records_gap(self):
        result = self.collect(parse_timeout=0.00001)
        folder = Path(result["path"])
        files = {r["path"]: r for r in table(folder, "files.csv.gz")}
        self.assertEqual(files["src.py"]["comment_status"], "parse_timeout_raw_retained")
        with gzip.open(folder / files["src.py"]["raw_blob"], "rb") as f:
            self.assertEqual(f.read(), (self.repo / "src.py").read_bytes())


if __name__ == "__main__":
    unittest.main(verbosity=2)
