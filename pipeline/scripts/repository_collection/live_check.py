#!/usr/bin/env python3
"""Check completed live samples, numeric queue order, and per-sample cleanup."""
import argparse
import ast
import csv
import gzip
import io
import json
from pathlib import Path
import statistics
import sys
import tokenize


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, required=True)
    args = parser.parse_args()
    run = args.run
    sys.path.insert(0, str(run / "code"))
    import collect
    import parallel_run

    meta = json.loads((run / "run.json").read_text())
    assert collect.sha256(run / "code/collect.py") == meta["collector_sha256"]
    queue = parallel_run.read_csv(run / "queue.csv")
    assert len(queue) == len({r["repository"] for r in queue}) == 435
    assert meta["workers"] == 1 and list(meta["shards"]) == ["0"]
    assert queue == parallel_run.read_csv(run / "shard-0.csv")
    assert collect.sha256(run / "shard-0.csv") == meta["shards"]["0"]["sha256"]
    assert queue == sorted(queue, key=lambda r: (r["size_kb"] == "", int(r["size_kb"] or 0), r["repository"]))
    content = (run / "workers/0/events.jsonl").read_text()
    events = [json.loads(line) for line in content[:content.rfind("\n") + 1].splitlines()]
    assert [r["repository"] for r in events] == [r["repository"] for r in queue[:len(events)]]
    by_repo = {r["repository"]: r for r in events}
    owners = [json.loads(f.read_text()) for f in Path(meta["scratch"]).glob("worker-*/study-clone-*/owner.json")]
    samples = []
    for repo in ["get-alex/sublimelinter-contrib-alex", "hospitalrun/hospitalrun-server-routes",
                 "developmentseed/geolambda", "operationcode/operationcode-pyback"]:
        event = by_repo[repo]
        assert event["status"] == "verified_clone_deleted"
        folder = Path(event["path"])
        manifest = collect.verify_export(folder)
        assert manifest["repository"] == repo and manifest["collector_sha256"] == meta["collector_sha256"]
        assert not any(owner["repository"] == repo for owner in owners)

        def table(name):
            with gzip.open(folder / name, "rt", encoding="utf-8", newline="") as handle:
                return list(csv.DictReader(handle))

        files = {(r["path_bytes_base64"], r["object_id"]): r for r in table("files.csv.gz")}
        comments, docs = table("comments.csv.gz"), table("documents.csv.gz")
        examples = []
        for row in comments[:3]:
            source = files[(row["path_bytes_base64"], row["object_id"])]
            with gzip.open(folder / source["raw_blob"], "rb") as handle:
                raw = handle.read()
            assert raw[int(row["start_byte"]):int(row["end_byte"])].decode("utf-8") == row["text"]
            examples.append({"path": row["path"], "kind": row["kind"], "start_line": row["start_line"],
                             "text_excerpt": row["text"][:160]})
        markdown = []
        for row in docs:
            if Path(row["path"]).suffix.lower() == ".md" and row["encoding"] in ("utf-8", "ascii"):
                source = files[(row["path_bytes_base64"], row["object_id"])]
                with gzip.open(folder / source["raw_blob"], "rb") as handle:
                    assert row["text"] == handle.read().decode(row["encoding"])
                markdown.append(row["path"])
        assert docs and markdown
        zero_comment_check = None
        if repo == "get-alex/sublimelinter-contrib-alex":
            # This project's only mapped code file has no comments/docstrings.
            # Check the actual source rather than requiring a nonempty table.
            source = next(r for r in files.values() if r["path"] == "linter.py")
            with gzip.open(folder / source["raw_blob"], "rt", encoding="utf-8") as handle:
                raw_text = handle.read()
            assert not any(t.type == tokenize.COMMENT for t in tokenize.generate_tokens(io.StringIO(raw_text).readline))
            nodes = (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
            assert not any(ast.get_docstring(n) for n in ast.walk(ast.parse(raw_text)) if isinstance(n, nodes))
            assert source["comment_status"] == "parsed" and not comments
            zero_comment_check = "Python tokenizer and AST independently confirm no comments or docstrings"
        else:
            assert comments
        samples.append({"repository": repo, "elapsed_seconds": event["elapsed_seconds"],
                        "snapshot_commit": manifest["snapshot_commit"], "counts": event["counts"],
                        "full_export_verification": "passed", "clone_absent": True,
                        "markdown_files_checked": markdown, "comment_examples": examples,
                        "zero_comment_check": zero_comment_check})
    new = [r for r in events if r["status"] == "verified_clone_deleted"]
    report = {"checked_at": collect.now(), "passed": True, "collector_sha256": meta["collector_sha256"],
              "workers": 1, "queue_repositories": len(queue),
              "known_sizes": sum(r["size_kb"] != "" for r in queue),
              "unknown_sizes_last": sum(r["size_kb"] == "" for r in queue),
              "queue_sort_and_execution_prefix_verified": True, "samples": samples,
              "new_completed_at_check": len(new), "processed_at_check": len(events),
              "failed_at_check": sum(r["status"] == "failed" for r in events),
              "preserved_exports": len(meta["reused_exports"]),
              "median_new_repo_seconds": statistics.median(r["elapsed_seconds"] for r in new),
              "timing_scope": "Completed smaller repositories; not an estimate for the largest repositories",
              "prior_interrupted_attempts_preserved": 5}
    parallel_run.atomic_json(run / "live-validation-20261007.json", report)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
