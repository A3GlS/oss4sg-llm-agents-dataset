#!/usr/bin/env python3
"""Read public-repository size estimates through the user's local GitHub CLI."""
import argparse
import csv
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--queue", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    args.destination.mkdir(parents=True, exist_ok=False)
    with args.queue.open(newline="", encoding="utf-8") as handle:
        queue = list(csv.DictReader(handle))
    rows = []
    env = os.environ.copy()
    env.pop("GH_DEBUG", None)
    for offset in range(0, len(queue), 40):
        batch = queue[offset:offset + 40]
        fields = []
        for index, row in enumerate(batch):
            owner, name = row["repository"].split("/", 1)
            fields.append(f'r{index}:repository(owner:{json.dumps(owner)},name:{json.dumps(name)})'
                          '{nameWithOwner diskUsage isPrivate isEmpty url}')
        query = "query { " + " ".join(fields) + " }"
        result = subprocess.run(["gh", "api", "graphql", "--input", "-"],
                                input=json.dumps({"query": query}), text=True, capture_output=True,
                                timeout=60, env=env)
        try:
            response = json.loads(result.stdout)
        except json.JSONDecodeError:
            raise RuntimeError("GitHub metadata request failed: " + result.stderr[-1000:])
        if not response.get("data"):
            raise RuntimeError("GitHub returned no repository metadata: " + json.dumps(response.get("errors")))
        timestamp = datetime.now(timezone.utc).isoformat()
        for index, original in enumerate(batch):
            data = response["data"].get(f"r{index}")
            private = data and data.get("isPrivate")
            row = {"repository": original["repository"], "size_kb": "", "resolved_repository": "",
                   "metadata_status": "unavailable", "is_empty": "", "queried_at": timestamp}
            if private:
                row["metadata_status"] = "not_public"
                response["data"][f"r{index}"] = {"isPrivate": True}
            elif data:
                row.update(size_kb=data["diskUsage"] if data["diskUsage"] is not None else "",
                           resolved_repository=data["nameWithOwner"], is_empty=data["isEmpty"],
                           metadata_status="available" if data["diskUsage"] is not None else "size_unavailable")
            rows.append(row)
        (args.destination / f"batch-{offset // 40:02}.json").write_text(
            json.dumps({"queried_at": timestamp, "query": query, "response": response}, indent=2) + "\n")
        print(f"Size metadata: {len(rows)}/{len(queue)}", flush=True)
    with (args.destination / "sizes.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(json.dumps({"repositories": len(rows), "known_sizes": sum(r["size_kb"] != "" for r in rows),
                      "source": "GitHub GraphQL Repository.diskUsage (kilobytes)",
                      "documentation": "https://docs.github.com/en/graphql/reference/repos#repository"}))


if __name__ == "__main__":
    main()
