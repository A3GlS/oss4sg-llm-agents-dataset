# Repository evidence collection

This pipeline creates the raw evidence corpus for the OSS4SG study. It does not classify projects, summarize their contents, or change supplied labels.

## The process

1. **Clone** one repository into a new, private temporary directory. The clone has full available branch/tag history, without a working-tree checkout. It never runs project code, Git hooks, submodule commands, or package installers from the downloaded project.
2. **Extract** commit records and the default branch's current file snapshot. Save comments and documentation as separate CSV tables. Preserve every tracked file's original bytes, including unsupported formats, so later corrections do not require another download.
3. **Save and publish** the closed gzip CSVs, original blobs and manifest, flush them to storage, then rename the staging directory into its final location.
4. **Delete** the temporary clone after saving succeeds, then continue to the next repository. Save failures retain the attempt and record the error.

Automatic verification was removed on October 7, 2026. Collection, reuse and finalization do not re-read CSVs or raw blobs, compare source comments, or validate line numbers. Existing exports are reused from their saved manifests. The offline `verify` command is available only when deliberately invoked; the production job never calls it. Finalization writes a manifest-based `final-summary.json` and `corpus-index.csv`, reporting exports as exported rather than verified.

All outputs are ordinary UTF-8 CSVs compressed with gzip. Compression preserves full text, newlines, commas, and quotation marks. Changed extractor code/settings use a new output run directory.

## What gets saved

Each repository has its own export directory, identified by the SHA-256 of its repository key. `manifest.json` supplies the readable repository name, URL, dates, default branch, snapshot commit, producing code hash, package versions, extraction settings, counts, and coverage gaps.

| File | Meaning |
| --- | --- |
| `commits.csv.gz` | One row per unique commit reachable from fetched branches/tags: hash, tree, parents, author/committer identities and dates, declared encoding, and full message. Base64-encoded original commit objects preserve signatures, extra headers, and non-UTF-8 bytes exactly. |
| `refs.csv.gz` | Fetched branch and tag names and their object IDs. |
| `files.csv.gz` | One row per tracked snapshot file or submodule reference: path, original filename bytes, Git mode/object ID, size, original-byte SHA-256, language, documentation detection rules, extraction status and counts. |
| `comments.csv.gz` | Comment/docstring text, language, original file identity, snapshot commit, line range and byte range. Notebook rows include the code-cell index; their locations are relative to that cell. |
| `documents.csv.gz` | Full text of document candidates, with file identity, snapshot, detection reasons and extraction status. PDFs have one row per page; notebooks one per Markdown cell. |
| `blobs/*.gz` | Lossless original bytes for **every tracked snapshot blob**, including binaries, symlink targets and unsupported file types. Identical blobs are stored once. Symlinks are recorded without following them. |
| `manifest.json` | Project metadata, exact source inventory digests, export checksums, producing environment and coverage. |

Prepared input manifests are kept separately: `queue.csv` deduplicates repository names; `memberships.csv` preserves every source row and its original labels/product association; `unresolved.csv` records DPGA products without an explicit repository link; `sources.json` records input file hashes. Registry labels and relevance explanations are not injected into repository evidence.

## How comments are detected

The extension, recognized filename or shebang selects a language parser. Tree-sitter selects language-specific comment nodes, rather than searching for `#`, `//` or `/*` in arbitrary text. Python's AST identifies real module/class/function docstrings, including concatenated/parenthesized strings. Ordinary strings, f-strings and byte strings are not docstrings.

HTML/Vue/Svelte script and style sections are separately parsed as JavaScript/TypeScript or CSS/SCSS when their attributes identify those languages. Notebook code cells are parsed using the declared notebook language. TeX uses an escaped-character scanner with common verbatim and URL commands excluded. Unsupported languages, syntax errors, failed parsers and timeouts are explicit file statuses. These rules have tests, but are not a proof that every language construct is covered.

## How documentation is detected

Candidate rules are recorded for each file:

- Names such as README, CONTRIBUTING, LICENSE, CHANGELOG, INSTALL, HELP and MANUAL.
- Documentation formats such as Markdown, reStructuredText, text, AsciiDoc, HTML, TeX, PDF, DOCX and notebooks.
- Files within doc/docs/documentation/help/manual/guides/wiki directories, including extensionless text. Code files in those directories retain their source-code role rather than being exported wholesale as prose.

Text formats retain their complete text, including markup. PDF extraction saves available text per page and records pages with no extractable text. DOCX extraction preserves body paragraphs, table text, line breaks/tabs, headers, footers, footnotes, endnotes and comment XML text; the original DOCX retains all other parts. Notebook documentation consists of Markdown cells. Unsupported binary document formats are recorded and retained raw.

## Scope and resource limits

The snapshot is the repository's default-branch HEAD **at collection time**, not automatically the historical version assessed by the original dataset. Commit history covers fetched branches/tags, not inaccessible or deleted remote history. Historical file versions and commit diffs, GitHub issue/PR discussions, submodule contents, LFS payloads and OCR are outside this version's extraction scope. LFS pointer files and submodule commit references remain in the inventory. Documentation discovery uses heuristics; all tracked bytes remain available for later review.

Default limits: 1 hour per clone; 20 GiB per clone/export budget; 5 GiB free-space floor; 32 MiB per file for parsing; 60 seconds per parser request; 2 GiB parser virtual-memory limit on Linux; 128 MiB DOCX expansion and 134,217,728 extracted-character limit per file; 10,000 PDF pages. Oversized/slow files retain all original bytes and an explicit status. A storage/history failure prevents clone deletion. Parser work is isolated in a reusable child process, restarted after a timeout/crash. Collection runs sequentially by default. Filesystem free space is checked; user/project quotas must be checked before a large collection.

## Commands

Python 3.10+ and Git are required. Create an isolated environment with `python3 -m venv .venv-collection`, then install the pinned `requirements.txt` using that environment's Python.

```bash
# Test extraction and cleanup using a local fixture, including deliberate corruption.
.venv-collection/bin/python -m unittest discover -s scripts/repository_collection -p test_collect.py -v

# Prepare Huang + DPGA source associations; the destination must be new.
.venv-collection/bin/python scripts/repository_collection/collect.py prepare \
  --root . --destination output/repository-collection/input-manifest

# Collect one repository. Use permanent storage for --output and scratch for --scratch.
.venv-collection/bin/python scripts/repository_collection/collect.py collect \
  --repository 5calls/5calls --url https://github.com/5calls/5calls.git \
  --output /path/to/permanent/exports --scratch /path/to/scratch/clones

# Verify an existing saved export independently of the clone.
.venv-collection/bin/python scripts/repository_collection/collect.py verify /path/to/permanent/exports/REPOSITORY_KEY

# Process a prepared queue; --limit is useful for a bounded smoke check.
.venv-collection/bin/python scripts/repository_collection/collect.py batch \
  --queue output/repository-collection/input-manifest/queue.csv \
  --output /path/to/permanent/exports --scratch /path/to/scratch/clones --limit 2
```

Batch mode prints one JSON outcome per repository and exits nonzero if any collection fails. Successful repositories remain reusable; failed ones retain `owner.json` and `failure.json` under scratch. Inspect the retained attempt and partial export before deciding whether to repair/recover or retry in a new scratch location. Do not delete retained attempts without checking what has been saved.

Use a new permanent output directory for each intentional collection snapshot. Heavy collection belongs in a Slurm CPU job. This pipeline does not call the model API or require GPUs.
