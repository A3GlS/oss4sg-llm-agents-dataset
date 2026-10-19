#!/usr/bin/env python3
"""Summarize saved manifests and collection outcomes without re-reading datasets."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path

import collect
import parallel_run


def finalize(run, workers=1):
    meta = json.loads((run / "run.json").read_text())
    summary = parallel_run.report(run)
    outcomes = {r["repository"]: r for r in parallel_run.read_csv(run / "outcomes.csv")}
    memberships = {r["repository"]: json.loads(r["original_row_json"])
                   for r in parallel_run.read_csv(run / "memberships.csv")}
    assigned = {r["repository"]: i for i in range(meta["workers"])
                for r in parallel_run.read_csv(run / meta["shards"][str(i)]["path"])}
    queue = parallel_run.read_csv(run / "queue.csv")
    expected = {r["repository"] for r in queue}
    published = parallel_run.export_folders(run, meta)
    def verify(folder):
        try:
            manifest = json.loads((folder / "manifest.json").read_text())
            if manifest["repository"] not in expected:
                raise ValueError("Export outside source queue")
            if manifest["repository"] in meta.get("reused_exports", {}):
                parallel_run.check_reused(meta, manifest["repository"], verify=False)
            elif manifest["collector_sha256"] != meta["collector_sha256"]:
                raise ValueError("Unexpected collector revision")
            if folder.name != hashlib.sha256(manifest["repository"].lower().encode()).hexdigest()[:20]:
                raise ValueError("Repository export directory mismatch")
            return manifest["repository"], manifest, None
        except Exception as error:
            return None, None, {"path": str(folder), "error": str(error)}
    verified = {}
    invalid = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for repository, manifest, error in pool.map(verify, published):
            if error:
                invalid.append(error)
            elif repository in verified:
                invalid.append({"repository": repository, "error": "Duplicate export"})
            else:
                verified[repository] = manifest
    rows = []
    counts = {name: 0 for name in collect.SCHEMAS}
    for entry in queue:
        repo = entry["repository"]
        outcome = outcomes.get(repo, {})
        manifest = verified.get(repo)
        state = "exported" if manifest else "failed" if outcome.get("status") == "failed" else "unattempted_or_interrupted"
        cleanup = outcome.get("status") in ("verified_clone_deleted", "already_verified", "reused_verified", "exported_clone_deleted", "already_exported", "reused_export")
        row = {"repository": repo, "source_url": entry["url"], "worker": assigned[repo],
               "collection_status": state, "cleanup_receipt": cleanup,
               "error": outcome.get("error", ""), "snapshot_commit": "", "export_path": "",
               "manifest_sha256": "", "commits": "", "files": "", "comments": "", "document_units": "",
               "study_class": memberships[repo]["study_class"],
               "source_membership_json": json.dumps(memberships[repo], ensure_ascii=False)}
        if manifest:
            folder = (Path(meta["reused_exports"][repo]["path"]) if repo in meta.get("reused_exports", {})
                      else run / "exports" / hashlib.sha256(repo.lower().encode()).hexdigest()[:20])
            row.update(snapshot_commit=manifest["snapshot_commit"], export_path=str(folder),
                       manifest_sha256=collect.sha256(folder / "manifest.json"))
            for name, column in [("commits.csv.gz", "commits"), ("files.csv.gz", "files"),
                                 ("comments.csv.gz", "comments"), ("documents.csv.gz", "document_units")]:
                row[column] = manifest["exports"][name]["rows"]
            for name in counts:
                counts[name] += manifest["exports"][name]["rows"]
        rows.append(row)
    collect.write_table(run / "corpus-index.csv", rows, list(rows[0]))
    retained = []
    scratch = Path(meta["scratch"])
    for owner in scratch.glob("worker-*/study-clone-*/owner.json"):
        receipt = json.loads(owner.read_text())
        failure = owner.parent / "failure.json"
        retained.append({"path": str(owner.parent), "owner": receipt,
                         "failure": json.loads(failure.read_text()) if failure.exists() else None})
    result = {"at": collect.now(), "run": str(run), "scope": meta["scope"],
              "repositories": len(queue), "exported_repositories": len(verified), "verification": "disabled_by_user",
              "failed": sum(r["collection_status"] == "failed" for r in rows),
              "unattempted_or_interrupted": sum(r["collection_status"] == "unattempted_or_interrupted" for r in rows),
              "missing_success_cleanup_receipts": [r["repository"] for r in rows
                                                    if r["collection_status"] == "exported" and not r["cleanup_receipt"]],
              "invalid_exports": invalid, "counts": counts, "retained_attempts": retained,
              "workers_finished": summary["finished"], "collector_sha256": meta["collector_sha256"],
              "finalizer_sha256": collect.sha256(Path(__file__)),
              "corpus_index_sha256": collect.sha256(run / "corpus-index.csv")}
    result["all_requested_repositories_collected"] = (
        len(verified) == len(queue) and not invalid and not result["missing_success_cleanup_receipts"]
        and not retained and summary["finished"])
    result["collection_attempts_finished"] = (summary["finished"]
                                               and result["unattempted_or_interrupted"] == 0)
    parallel_run.atomic_json(run / "final-summary.json", result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    result = finalize(args.run, args.workers)
    if not result["all_requested_repositories_collected"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
