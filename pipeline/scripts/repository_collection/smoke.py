#!/usr/bin/env python3
"""Bounded server verification on two existing study repositories, no model calls."""
import argparse
import json
from pathlib import Path
import subprocess
import sys
import time

import collect


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    parser.add_argument("--scratch", required=True)
    args = parser.parse_args()
    output, scratch = Path(args.output), Path(args.scratch)
    output.mkdir(parents=True, exist_ok=True)
    scratch.mkdir(parents=True, exist_ok=True)
    scripts = Path(__file__).resolve().parent
    with (output / "server-tests.txt").open("w") as log:
        subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", str(scripts),
                        "-p", "test_collect.py", "-v"], stdout=log, stderr=subprocess.STDOUT, check=True)
    results = []
    for repository in ("5calls/5calls", "1000hz/bootstrap-validator"):
        started = time.monotonic()
        result = collect.collect(repository, "https://github.com/" + repository + ".git",
                                 output / "exports", scratch)
        verified = collect.verify_export(Path(result["path"]))
        result.update(repository=repository, elapsed_seconds=round(time.monotonic() - started, 3),
                      snapshot_commit=verified["snapshot_commit"])
        results.append(result)
        collect.dump(output / "smoke-summary.json", {"fixture_tests": "passed", "repositories": results,
                                                    "scratch_entries": [p.name for p in scratch.iterdir()]})
        print(json.dumps(result), flush=True)
    if list(scratch.iterdir()):
        raise RuntimeError("Unexpected remaining scratch entries")
    print("Two real repositories verified; temporary clones deleted.", flush=True)


if __name__ == "__main__":
    main()
