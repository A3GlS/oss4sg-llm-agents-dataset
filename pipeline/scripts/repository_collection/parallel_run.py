#!/usr/bin/env python3
"""CPU workers with source membership, optional size ordering and durable receipts."""
import argparse
import csv
import fcntl
import json
import os
from pathlib import Path
import subprocess
import time

import collect


def atomic_json(path, value):
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    sync_directory(path.parent)


def sync_directory(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def read_csv(path):
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def order_by_size(queue, sizes):
    size_rows = read_csv(sizes)
    estimates = {row["repository"]: row for row in size_rows}
    if len(estimates) != len(size_rows) or {r["repository"] for r in queue} != set(estimates):
        raise ValueError("Size metadata must match the selected queue exactly")
    expanded = []
    for original in queue:
        estimate = estimates[original["repository"]]
        row = {**original, "size_kb": estimate["size_kb"], "size_status": estimate["metadata_status"],
               "resolved_repository": estimate["resolved_repository"]}
        if row["size_kb"] and int(row["size_kb"]) < 0:
            raise ValueError("Negative repository size")
        expanded.append(row)
    return sorted(expanded, key=lambda row: (row["size_kb"] == "", int(row["size_kb"] or 0), row["repository"]))


def prepare(source, destination, scratch, workers, sizes=None, reuse_run=None):
    if workers < 1:
        raise ValueError("At least one worker required")
    memberships = read_csv(source / "memberships.csv")
    # Include the source-list conflict without resolving or changing its label.
    selected = [r for r in memberships if r["dataset"] == "huang"
                and json.loads(json.loads(r["original_row_json"])["oss4sg_source_lines_json"])]
    repositories = {r["repository"] for r in selected}
    queue = [r for r in read_csv(source / "queue.csv") if r["repository"] in repositories]
    if len(queue) != len(repositories) or len({r["repository"] for r in queue}) != len(queue):
        raise ValueError("Source membership and queue do not match exactly")
    if sizes is not None:
        queue = order_by_size(queue, sizes)
    reused = prior_exports(reuse_run, queue) if reuse_run is not None else {}
    destination.mkdir(parents=True, exist_ok=False)
    (destination / "workers").mkdir()
    (destination / "exports").mkdir()
    fields = list(queue[0])
    collect.write_table(destination / "queue.csv", queue, fields)
    collect.write_table(destination / "memberships.csv", selected, list(selected[0]))
    shards = {}
    for index in range(workers):
        path = destination / f"shard-{index}.csv"
        collect.write_table(path, queue[index::workers], fields)
        shards[str(index)] = {"path": path.name, "sha256": collect.sha256(path),
                              "repositories": len(queue[index::workers])}
    meta = {"created_at": collect.now(), "scope": "Huang original OSS4SG source-list membership",
            "repositories": len(queue), "workers": workers, "shards": shards,
            "scratch": str(scratch), "collector_sha256": collect.sha256(Path(collect.__file__)),
            "runner_sha256": collect.sha256(Path(__file__)),
            "source_sha256": {name: collect.sha256(source / name) for name in
                              ("queue.csv", "memberships.csv", "sources.json")},
            "source_manifest": json.loads((source / "sources.json").read_text()),
            "excluded": ["conventional-only Huang repositories", "DPGA-only repositories", "Fang"],
            "conflicting_labels": [r["repository"] for r in selected
                                   if json.loads(r["original_row_json"])["study_class"] == "conflict"]}
    if sizes is not None:
        meta["ordering"] = {"field": "GitHub Repository.diskUsage", "units": "kilobytes",
                            "direction": "ascending", "unknown_sizes": "last",
                            "source_sha256": collect.sha256(sizes),
                            "known_sizes": sum(row["size_kb"] != "" for row in queue)}
    meta["reused_exports"] = reused
    meta["verification"] = "disabled_by_user"
    atomic_json(destination / "run.json", meta)
    return meta


def prior_exports(prior_run, queue):
    """Reuse saved exports from their manifests without re-reading their data."""
    prior_run = Path(prior_run).resolve()
    prior_meta = json.loads((prior_run / "run.json").read_text())
    expected = {row["repository"]: row["url"] for row in queue}
    outcomes = {}
    for events in (prior_run / "workers").glob("*/events.jsonl"):
        content = events.read_text()
        for line in content[:content.rfind("\n") + 1].splitlines():
            receipt = json.loads(line)
            outcomes[receipt["repository"]] = receipt
    retained = {json.loads(owner.read_text())["repository"] for owner in
                Path(prior_meta["scratch"]).glob("worker-*/study-clone-*/owner.json")}
    result = {}
    for repo, entry in prior_meta.get("reused_exports", {}).items():
        if repo not in expected or entry["source_url"] != expected[repo]:
            raise ValueError("Inherited export source does not match selected queue")
        result[repo] = entry
    for folder in (prior_run / "exports").iterdir():
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        manifest = json.loads((folder / "manifest.json").read_text())
        repo = manifest["repository"]
        if repo not in expected or manifest["source_url"] != expected[repo]:
            raise ValueError("Prior export source does not match selected queue")
        if manifest["collector_sha256"] != prior_meta["collector_sha256"]:
            raise ValueError("Prior export collector mismatch")
        if manifest["max_parse_bytes"] != 32 * 1024**2 or manifest["parse_timeout"] != 60:
            raise ValueError("Prior export extraction settings differ")
        if folder.name != collect.hashlib.sha256(repo.lower().encode()).hexdigest()[:20]:
            raise ValueError("Prior export directory mismatch")
        if repo in retained or outcomes.get(repo, {}).get("status") not in ("verified_clone_deleted", "already_verified", "exported_clone_deleted", "already_exported"):
            raise ValueError("Prior export has no confirmed clone cleanup: " + repo)
        result[repo] = {"path": str(folder), "manifest_sha256": collect.sha256(folder / "manifest.json"),
                        "collector_sha256": manifest["collector_sha256"], "source_url": manifest["source_url"],
                        "max_parse_bytes": manifest["max_parse_bytes"], "parse_timeout": manifest["parse_timeout"],
                        "prior_run": str(prior_run), "prior_run_sha256": collect.sha256(prior_run / "run.json"),
                        "cleanup_receipt": outcomes[repo]}
    return result


def check_reused(meta, repository, verify=False):
    entry = meta.get("reused_exports", {})[repository]
    folder = Path(entry["path"])
    if collect.sha256(folder / "manifest.json") != entry["manifest_sha256"]:
        raise ValueError("Reused export manifest changed")
    manifest = json.loads((folder / "manifest.json").read_text())
    if manifest["repository"] != repository or any(manifest[k] != entry[k] for k in
            ("collector_sha256", "source_url", "max_parse_bytes", "parse_timeout")):
        raise ValueError("Reused export provenance mismatch")
    return manifest


def export_folders(run, meta):
    local = [p for p in (run / "exports").iterdir() if p.is_dir() and not p.name.startswith(".")]
    return local + [Path(entry["path"]) for entry in meta.get("reused_exports", {}).values()]


def quota_row(text, fileset):
    lines = [line.split(":") for line in text.splitlines() if line.startswith("mmlsquota:")]
    header = next(parts for parts in lines if parts[2] == "HEADER")
    rows = [dict(zip(header, parts)) for parts in lines if parts[2] != "HEADER"]
    return next(row for row in rows if row.get("filesetname") == fileset)


def check_quotas(run):
    """Cache checks across workers for 60s; keep 150GiB below each soft quota."""
    with (run / "quota.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        cache = run / "quota.json"
        if cache.exists():
            prior = json.loads(cache.read_text())
            if time.time() - prior["checked_epoch"] < 60 and prior["healthy"]:
                return
        receipts = []
        healthy = True
        for flag, identity, fileset in [("-g", "researchgroup", "project"), ("-u", "researchuser", "scratch")]:
            result = subprocess.run(["/usr/lpp/mmfs/bin/mmlsquota", "-Y", flag, identity, "global"],
                                    text=True, capture_output=True, check=True, timeout=30)
            row = quota_row(result.stdout, fileset)
            limits = [int(row[k]) for k in ("blockQuota", "blockLimit") if int(row[k]) > 0]
            if not limits:
                raise ValueError("No configured quota found for " + fileset)
            headroom_kib = min(limits) - int(row["blockUsage"]) - int(row["blockInDoubt"])
            healthy = healthy and headroom_kib > 150 * 1024**2
            receipts.append({"identity": identity, "fileset": fileset, "row": row,
                             "headroom_gib": headroom_kib / 1024**2})
        atomic_json(cache, {"checked_at": collect.now(), "checked_epoch": time.time(),
                            "healthy": healthy, "receipts": receipts})
        if not healthy:
            raise ValueError("Quota headroom below the shared 150 GiB reserve; worker stopped")


def worker(run, index):
    meta = json.loads((run / "run.json").read_text())
    shard = meta["shards"][str(index)]
    if (meta["collector_sha256"] != collect.sha256(Path(collect.__file__))
            or meta["runner_sha256"] != collect.sha256(Path(__file__))
            or shard["sha256"] != collect.sha256(run / shard["path"])):
        raise ValueError("Frozen code or input has changed")
    folder = run / "workers" / str(index)
    folder.mkdir(exist_ok=True)
    with (folder / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = read_csv(run / shard["path"])
        completed = failed = 0
        scratch = Path(meta["scratch"]) / f"worker-{index}"
        event_path = folder / "events.jsonl"
        if event_path.exists():
            content = event_path.read_bytes()
            end = content.rfind(b"\n") + 1
            if end != len(content):
                # Preserve an interrupted receipt before repairing the append boundary.
                tail = folder / f"interrupted-event-{time.time_ns()}.bin"
                with tail.open("xb") as saved:
                    saved.write(content[end:])
                    saved.flush()
                    os.fsync(saved.fileno())
                sync_directory(folder)
                with event_path.open("r+b") as saved:
                    saved.truncate(end)
                    saved.flush()
                    os.fsync(saved.fileno())
        with event_path.open("a", encoding="utf-8") as events:
            for position, row in enumerate(rows):
                check_quotas(run)
                started = time.monotonic()
                active = {"state": "collecting", "worker": index, "position": position + 1,
                          "total": len(rows), "repository": row["repository"],
                          "at": collect.now(), "job_id": os.environ.get("SLURM_JOB_ID")}
                atomic_json(folder / "status.json", active)
                print(json.dumps(active), flush=True)
                try:
                    if row["repository"] in meta.get("reused_exports", {}):
                        check_reused(meta, row["repository"])
                        result = {"status": "reused_export", "path": meta["reused_exports"][row["repository"]]["path"]}
                    else:
                        result = collect.collect(row["repository"], row["url"], run / "exports", scratch)
                    completed += 1
                except Exception as error:
                    failed += 1
                    result = {"status": "failed", "error": str(error), "type": type(error).__name__}
                receipt = {"repository": row["repository"], "worker": index, "at": collect.now(),
                           "elapsed_seconds": round(time.monotonic() - started, 3), **result}
                events.write(json.dumps(receipt, ensure_ascii=False) + "\n")
                events.flush()
                os.fsync(events.fileno())
                print(json.dumps(receipt, ensure_ascii=False), flush=True)
                atomic_json(folder / "status.json", {**active, "state": "between_repositories",
                            "last_result": receipt, "completed": completed, "failed": failed})
        summary = {"state": "finished", "worker": index, "at": collect.now(),
                   "completed": completed, "failed": failed, "total": len(rows)}
        atomic_json(folder / "status.json", summary)
        print(json.dumps(summary), flush=True)
        return 1 if failed else 0


def report(run):
    meta = json.loads((run / "run.json").read_text())
    outcomes = {}
    workers = []
    for index in range(meta["workers"]):
        folder = run / "workers" / str(index)
        if (folder / "events.jsonl").exists():
            contents = (folder / "events.jsonl").read_text()
            # A concurrent writer may not yet have completed its final line.
            for line in contents[:contents.rfind("\n") + 1].splitlines():
                if line.strip():
                    row = json.loads(line)
                    outcomes[row["repository"]] = row
        if (folder / "status.json").exists():
            workers.append(json.loads((folder / "status.json").read_text()))
    counts = {name: 0 for name in collect.SCHEMAS}
    coverage = {}
    successful = 0
    exported_repositories = set()
    # Published manifests supply saved row counts; no dataset verification here.
    for export in export_folders(run, meta):
        manifest = json.loads((export / "manifest.json").read_text())
        repo = manifest["repository"]
        if repo in meta.get("reused_exports", {}):
            if export != Path(meta["reused_exports"][repo]["path"]):
                raise ValueError("Duplicate local/reused export")
            check_reused(meta, repo, verify=False)
        elif manifest["collector_sha256"] != meta["collector_sha256"]:
            raise ValueError("Export code hash mismatch")
        if repo in exported_repositories:
            raise ValueError("Duplicate export")
        exported_repositories.add(manifest["repository"])
        successful += 1
        for name in counts:
            counts[name] += manifest["exports"][name]["rows"]
        for key, value in manifest["coverage"].items():
            coverage[key] = coverage.get(key, 0) + value
    failed = [row for repo, row in outcomes.items()
              if row["status"] == "failed" and repo not in exported_repositories]
    result = {"at": collect.now(), "scope": meta["scope"], "repositories": meta["repositories"],
              "published_exports": successful, "failed": len(failed),
              "remaining": meta["repositories"] - successful - len(failed),
              "counts": counts, "coverage": coverage, "workers": workers, "failures": failed,
              "finished": len(workers) == meta["workers"] and all(w["state"] == "finished" for w in workers)}
    atomic_json(run / "summary.json", result)
    fields = ["repository", "worker", "status", "at", "elapsed_seconds", "error", "path"]
    collect.write_table(run / "outcomes.csv", [{k: row.get(k, "") for k in fields}
                                               for row in sorted(outcomes.values(), key=lambda r: r["repository"])], fields)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    make = commands.add_parser("prepare")
    make.add_argument("--source", type=Path, required=True)
    make.add_argument("--run", type=Path, required=True)
    make.add_argument("--scratch", type=Path, required=True)
    make.add_argument("--workers", type=int, default=1)
    make.add_argument("--sizes", type=Path)
    make.add_argument("--reuse-run", type=Path)
    execute = commands.add_parser("worker")
    execute.add_argument("--run", type=Path, required=True)
    execute.add_argument("--index", type=int, required=True)
    status = commands.add_parser("report")
    status.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    if args.command == "prepare":
        result = prepare(args.source, args.run, args.scratch, args.workers, args.sizes, args.reuse_run)
    elif args.command == "worker":
        raise SystemExit(worker(args.run, args.index))
    else:
        result = report(args.run)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
