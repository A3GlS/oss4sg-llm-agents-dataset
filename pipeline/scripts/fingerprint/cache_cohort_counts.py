"""Cache aggregate GitHub totals in small GraphQL batches using local gh auth.

No credentials are copied, printed or stored. Each batch is attempted once;
missing repositories/API errors stay explicit rather than becoming zero.
"""
import argparse
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess

from .github_counts import FIELDS


def cache_counts(queue, output, batch_size=25):
    output.mkdir(parents=True, exist_ok=True)
    with queue.open(newline="") as stream:
        names = list(dict.fromkeys(row["repository"].lower() for row in csv.DictReader(stream)))
    pending = [n for n in names if not (output / (n.replace("/", "__") + ".json")).exists()]
    saved = 0
    for start in range(0, len(pending), batch_size):
        batch = pending[start:start + batch_size]
        fields = """stargazerCount forkCount watchers{totalCount}
        openIssues:issues(states:OPEN){totalCount} closedIssues:issues(states:CLOSED){totalCount}
        openPR:pullRequests(states:OPEN){totalCount} closedPR:pullRequests(states:CLOSED){totalCount}
        mergedPR:pullRequests(states:MERGED){totalCount}"""
        queries = []
        for i, name in enumerate(batch):
            owner, repo = name.split("/", 1)
            queries.append(f"r{i}:repository(owner:{json.dumps(owner)},name:{json.dumps(repo)}){{{fields}}}")
        result = subprocess.run(["gh", "api", "graphql", "--input", "-"],
                                input=json.dumps({"query": "query{" + "\n".join(queries) + "}"}),
                                text=True, capture_output=True, timeout=90)
        try:
            answer = json.loads(result.stdout)
        except ValueError:
            answer = {"errors": [{"message": "GitHub aggregate batch returned no JSON; exit " + str(result.returncode)}]}
        for i, name in enumerate(batch):
            alias = f"r{i}"
            row = (answer.get("data") or {}).get(alias)
            errors = [e.get("message", "Unknown API error") for e in answer.get("errors", [])
                      if not e.get("path") or e["path"][0] == alias]
            cache = {"repository": name, "fetched_at": datetime.now(timezone.utc).isoformat(),
                     "counts": dict.fromkeys(FIELDS), "errors": errors,
                     "source": "GitHub aggregate counts", "transport": "GraphQL aggregate cohort batch"}
            if row:
                cache["counts"].update(stars=row["stargazerCount"], forks=row["forkCount"],
                    subscribers=row["watchers"]["totalCount"], open_issues=row["openIssues"]["totalCount"],
                    closed_issues=row["closedIssues"]["totalCount"], open_prs=row["openPR"]["totalCount"],
                    closed_prs=row["closedPR"]["totalCount"] + row["mergedPR"]["totalCount"],
                    merged_prs=row["mergedPR"]["totalCount"])
            elif not errors:
                cache["errors"].append("Repository totals unavailable")
            (output / (name.replace("/", "__") + ".json")).write_text(json.dumps(cache, indent=2) + "\n")
            saved += 1
        print(f"Cached aggregate totals: {saved}/{len(pending)}", flush=True)
    return {"repositories": len(names), "new_cache_entries": saved}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(cache_counts(args.queue, args.output)))
