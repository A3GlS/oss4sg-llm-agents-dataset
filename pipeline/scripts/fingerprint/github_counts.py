"""Cached project totals only: never request commit or interaction detail."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request

FIELDS = ("stars", "forks", "subscribers", "open_issues", "closed_issues", "open_prs", "closed_prs", "merged_prs")


def fetch(repository, cache_dir, refresh=False, offline=False):
    owner, name = repository.split("/", 1)
    path = Path(cache_dir) / (repository.replace("/", "__") + ".json")
    if path.exists() and (offline or not refresh):
        return json.loads(path.read_text())
    result = {"repository": repository, "fetched_at": datetime.now(timezone.utc).isoformat(),
              "counts": {key: None for key in FIELDS}, "errors": [], "source": "GitHub aggregate counts"}
    if offline:
        result["errors"].append("No cached GitHub counts; offline mode")
        return result
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token and shutil.which("gh"):
        auth = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True)
        if auth.returncode == 0:
            token = auth.stdout.strip()
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "OSS4SG-fingerprint"}
    if token:
        headers["Authorization"] = "Bearer " + token

    def request(url, body=None):
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None, headers=headers)
        with urllib.request.urlopen(req, timeout=30) as response:
            return json.load(response)

    try:
        if token:
            query = '''query($owner:String!,$name:String!){repository(owner:$owner,name:$name){
              stargazerCount forkCount watchers{totalCount}
              openIssues:issues(states:OPEN){totalCount} closedIssues:issues(states:CLOSED){totalCount}
              openPR:pullRequests(states:OPEN){totalCount} closedPR:pullRequests(states:CLOSED){totalCount}
              mergedPR:pullRequests(states:MERGED){totalCount}}}'''
            answer = request("https://api.github.com/graphql", {"query": query, "variables": {"owner": owner, "name": name}})
            if answer.get("errors"):
                raise ValueError("GraphQL request failed: " + "; ".join(e["message"] for e in answer["errors"]))
            row = answer["data"]["repository"]
            result["counts"].update(stars=row["stargazerCount"], forks=row["forkCount"], subscribers=row["watchers"]["totalCount"],
                                    open_issues=row["openIssues"]["totalCount"], closed_issues=row["closedIssues"]["totalCount"],
                                    open_prs=row["openPR"]["totalCount"],
                                    closed_prs=row["closedPR"]["totalCount"] + row["mergedPR"]["totalCount"],
                                    merged_prs=row["mergedPR"]["totalCount"])
            result["transport"] = "one GraphQL totals query"
        else:
            row = request("https://api.github.com/repos/" + repository)
            result["counts"].update(stars=row["stargazers_count"], forks=row["forks_count"], subscribers=row["subscribers_count"])
            result["transport"] = "REST repository metadata and search totals"
            for field, qualifiers in [("open_issues", "is:issue is:open"), ("closed_issues", "is:issue is:closed"),
                                      ("open_prs", "is:pr is:open"), ("closed_prs", "is:pr is:closed"), ("merged_prs", "is:pr is:merged")]:
                q = urllib.parse.urlencode({"q": "repo:" + repository + " " + qualifiers, "per_page": 1})
                try:
                    data = request("https://api.github.com/search/issues?" + q)
                    if data.get("incomplete_results"):
                        result["errors"].append(field + ": incomplete search response")
                    else:
                        result["counts"][field] = data["total_count"]
                except (urllib.error.URLError, ValueError) as exc:
                    result["errors"].append(field + ": " + str(exc))
                    if isinstance(exc, urllib.error.HTTPError) and exc.code in (403, 429):
                        break
    except (urllib.error.URLError, ValueError, KeyError, TypeError) as exc:
        result["errors"].append(str(exc))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, indent=2) + "\n")
    return result
