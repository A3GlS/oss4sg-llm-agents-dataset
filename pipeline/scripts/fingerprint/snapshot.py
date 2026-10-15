"""Current tracked-source characteristics from saved blobs and comment spans."""
from collections import defaultdict
import gzip
import json
from .data import read_rows


def _without_ranges(raw, spans):
    last, chunks = 0, []
    for start, end in sorted(spans):
        start, end = max(0, start), min(len(raw), end)
        if end <= last:
            continue
        chunks.append(raw[last:max(last, start)])
        chunks.append(b"\n" * raw[max(last, start):end].count(b"\n"))
        last = end
    chunks.append(raw[last:])
    return b"".join(chunks)


def analyze(folder):
    comments = defaultdict(list)
    comment_lines = defaultdict(set)
    comment_characters = 0
    for row in read_rows(folder / "comments.csv.gz"):
        if row.get("source_unit") not in ("", "file"):
            continue
        comments[row["path"]].append((int(row["start_byte"]), int(row["end_byte"])))
        comment_lines[row["path"]].update(range(int(row["start_line"]), int(row["end_line"]) + 1))
        comment_characters += len(row["text"])
    totals = dict(source_file_count=0, total_lines_of_code=0, non_comment_nonblank_lines=0,
                  total_characters=0, code_characters=0, comment_line_count=0,
                  comment_character_count=comment_characters, readme_character_count=0,
                  tracked_snapshot_bytes=0, skipped_source_files=0, unparsed_source_files=0)
    gaps = []
    for row in read_rows(folder / "files.csv.gz"):
        totals["tracked_snapshot_bytes"] += int(row["size_bytes"] or 0)
        if not row.get("raw_blob") or row["mode"] == "120000":
            continue
        readme = row["path"].rsplit("/", 1)[-1].casefold().startswith("readme")
        if not row.get("language") and not readme:
            continue
        # Read the source once to calculate requested measures, not to verify the export.
        with gzip.open(folder / row["raw_blob"], "rb") as stream:
            raw = stream.read()
        if b"\0" in raw:
            totals["skipped_source_files"] += 1
            continue
        encoding = row.get("encoding") or "utf-8"
        if encoding in ("not_decoded", "", "binary"):
            encoding = "utf-8"
        try:
            text = raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            encoding = "utf-8"
            text = raw.decode("utf-8", "replace")
            gaps.append({"path": row["path"], "reason": "text decoded with replacement"})
        if readme:
            totals["readme_character_count"] += len(text)
        if not row.get("language"):
            continue
        totals["source_file_count"] += 1
        totals["total_lines_of_code"] += len(text.splitlines())
        totals["total_characters"] += len(text)
        clean = _without_ranges(raw, comments[row["path"]]).decode(encoding, "replace")
        totals["code_characters"] += len(clean)
        totals["non_comment_nonblank_lines"] += sum(bool(line.strip()) for line in clean.splitlines())
        totals["comment_line_count"] += len(comment_lines[row["path"]])
        if row["comment_status"] != "parsed":
            totals["unparsed_source_files"] += 1
            if len(gaps) < 30:
                gaps.append({"path": row["path"], "reason": row["comment_status"]})
    totals["saved_snapshot_mb"] = totals["tracked_snapshot_bytes"] / 1024**2
    totals["code_to_comment_character_ratio"] = totals["code_characters"] / comment_characters if comment_characters else None
    totals["code_to_comment_line_ratio"] = totals["non_comment_nonblank_lines"] / totals["comment_line_count"] if totals["comment_line_count"] else None
    return {"metrics": totals, "coverage_gaps": gaps,
            "method": "Mapped text files at exported HEAD; comment/docstring spans from collector. Notebook-cell spans excluded from file byte subtraction.",
            "limitations": ["Saved snapshot MB is not Git repository disk size.",
                            "Unsupported parser/language gaps affect code/comment measures.",
                            "Non-comment lines count nonblank lines; extractor/tool definitions may differ."]}
