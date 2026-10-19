"""Analyze a final collection index or an explicit completed-export snapshot."""
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys


def save(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2) + "\n")
    temporary.replace(path)


def main():
    if not os.environ.get("SLURM_JOB_ID"):
        raise RuntimeError("This workflow must run inside its Slurm allocation")
    root = Path(__file__).resolve().parents[2]
    output = Path(os.environ["OSS4SG_FINGERPRINT_RUN"])
    collection = Path(os.environ["OSS4SG_COLLECTION_RUN"])
    results = output / "results"
    status = {"job_id": os.environ["SLURM_JOB_ID"], "started_at": datetime.now(timezone.utc).isoformat(),
              "collection_run": str(collection), "output": str(results), "collection_retries": False}
    if (output / "workflow-status.json").exists():
        raise RuntimeError("This run has already started; use its receipt instead of running it twice")
    def update(**fields):
        status.update(fields, updated_at=datetime.now(timezone.utc).isoformat())
        save(output / "workflow-status.json", status)
    try:
        update(state="preparing")
        summary_path = Path(os.environ.get("OSS4SG_INPUT_SUMMARY", collection / "final-summary.json"))
        index = Path(os.environ.get("OSS4SG_INPUT_INDEX", collection / "corpus-index.csv"))
        if not summary_path.exists() or not index.exists():
            update(state="blocked", reason="Collection ended without its final summary/index; no collection retry was attempted")
            return 2
        summary = json.loads(summary_path.read_text())
        update(input_summary=str(summary_path), input_index=str(index),
               input_scope=summary.get("input_scope", "final_collection"))
        with index.open(newline="") as stream:
            rows = list(csv.DictReader(stream))
        exported = [r for r in rows if r["collection_status"] == "exported"]
        if not exported:
            update(state="blocked", reason="No successful saved exports in collection index")
            return 2
        save(output / "collection-summary.json", summary)
        labels = [{"repository": r["repository"], "group": "OSS4SG",
                   "label_provenance": "Huang original OSS4SG source-list membership; no new classification"} for r in exported]
        save(output / "labels.json", labels)
        cutoff = datetime.now(timezone.utc).isoformat()
        update(state="analyzing", collection_exported=len(exported),
               collection_failed=summary.get("failed"),
               collection_unattempted=summary.get("unattempted_or_interrupted"), cutoff=cutoff,
               collection_attempts_finished=summary.get("collection_attempts_finished"))
        command = [sys.executable, "-m", "scripts.fingerprint", "run", "--index", str(index),
                   "--labels", str(output / "labels.json"), "--output", str(results),
                   "--github-cache", str(output / "github-cache"), "--offline", "--cutoff", cutoff, "--no-plots"]
        result = subprocess.run(command, cwd=root)
        update(analysis_exit_code=result.returncode)
        if not (results / "project-metrics.csv").exists():
            update(state="failed", reason="Analysis did not produce project measurements")
            return result.returncode or 1
        update(state="rendering")
        render = subprocess.run([sys.executable, "-m", "scripts.fingerprint", "render", "--output", str(results)], cwd=root)
        receipt = json.loads((results / "run.json").read_text())
        update(state="completed" if result.returncode == 0 and render.returncode == 0 else "partial",
               render_exit_code=render.returncode, analyzed_projects=receipt.get("projects"),
               analysis_status_counts=receipt.get("analysis_status_counts"), failures=receipt.get("failures"),
               finished_at=datetime.now(timezone.utc).isoformat())
        return 0 if status["state"] == "completed" else 1
    except Exception as exc:
        update(state="failed", reason=type(exc).__name__ + ": " + str(exc))
        raise


if __name__ == "__main__":
    raise SystemExit(main())
