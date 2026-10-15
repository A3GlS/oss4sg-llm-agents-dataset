"""Read the existing export format; no dataset verification or Git re-mining."""
from __future__ import annotations
import csv
import gzip
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

csv.field_size_limit(sys.maxsize)


def read_rows(path):
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        yield from csv.DictReader(stream)


def timestamp(value):
    try:
        return datetime.fromtimestamp(int(value), timezone.utc)
    except (ValueError, TypeError):
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def is_bot(name, email):
    combined = (name + " " + email).casefold()
    return bool(re.search(r"\[bot\]|(?:^|[\s+._-])bot(?:[\s+._@-]|$)|dependabot|greenkeeper|github-actions", combined))


def load_export(path, cutoff=None, exclude_bots=True):
    path = Path(path)
    manifest = json.loads((path / "manifest.json").read_text())
    cutoff_dt = timestamp(cutoff or manifest["exported_at"])
    commits, seen = [], set()
    dropped = {"bots": 0, "future_commits": 0, "duplicate_commit_ids": 0, "invalid_timestamps": 0}
    for row in read_rows(path / "commits.csv.gz"):
        if row["commit"] in seen:
            dropped["duplicate_commit_ids"] += 1
            continue
        seen.add(row["commit"])
        name = row["author_name"].strip()
        email = row["author_email"].strip().casefold()
        if exclude_bots and is_bot(name, email):
            dropped["bots"] += 1
            continue
        try:
            dt = timestamp(row["author_timestamp"])
        except (ValueError, OverflowError, OSError):
            dropped["invalid_timestamps"] += 1
            continue
        if dt > cutoff_dt:
            dropped["future_commits"] += 1
            continue
        commits.append({"repository": manifest["repository"].lower(), "commit": row["commit"],
                        "identity": email or "name:" + " ".join(name.casefold().split()),
                        "name": name, "email": email, "timestamp": dt.isoformat(),
                        "message": row["message"]})
    commits.sort(key=lambda row: (row["timestamp"], row["commit"]))
    return {"path": str(path.resolve()), "manifest": manifest, "commits": commits,
            "cutoff": cutoff_dt.isoformat(), "excluded": dropped,
            "identity_method": "normalized-email; normalized-name fallback only when email absent",
            "history_scope": manifest.get("scope", {}).get("history", "all exported commits")}


def discover_exports(root):
    root = Path(root)
    if (root / "manifest.json").exists():
        return [root]
    return sorted(p.parent for p in root.glob("*/manifest.json") if not p.parent.name.startswith("."))


def load_index(path):
    """Use final corpus-index paths including earlier reused export directories."""
    index = Path(path).resolve()
    with index.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    paths = []
    for row in rows:
        location = next((row.get(k) for k in ("path", "export_path", "output_path") if row.get(k)), None)
        if row.get("collection_status", "exported") == "exported":
            if not location:
                raise ValueError("Exported index row has no export path: " + str(row.get("repository", "unknown")))
            folder = Path(location)
            paths.append(folder if folder.is_absolute() else index.parent / folder)
    return paths
