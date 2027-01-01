"""Replay archived PR reviews against local Git objects. No fetch, posting or state writes."""
import collections
import json
from pathlib import Path
import subprocess
from pr_sweep_checks import validate, right_hunks


def replay(runs, clones, pattern="202612*"):
    counts = collections.Counter()
    prs = set()
    for payload in sorted(runs.glob(f"{pattern}/*/payload.json")):
        path = payload.parent / "lane.json"
        if not path.is_file():
            continue
        lane = json.loads(path.read_text())
        pr = (lane["repo"], lane["n"])
        rev = "origin/" + lane["base"] + "..." + lane["head"]
        git = ["git", "--no-lazy-fetch", "-C", str(clones / lane["repo"]), "diff",
               "--no-ext-diff", "--no-textconv"]
        result = subprocess.run(git + [rev], capture_output=True, text=True)
        if result.returncode or sum(line.startswith("diff --git ") for line in result.stdout.splitlines()) != lane["size"]["files"]:
            counts["unavailable"] += 1
            continue
        data = json.loads(payload.read_text())
        prs.add(pr)
        try:
            validate(lane, payload.name, data, right_hunks(result.stdout))
            outcome = "accepted"
        except ValueError as exc:
            outcome = str(exc)
        counts[outcome] += 1
        yield path.parent, lane, outcome
    print(f"{len(prs)} unique PRs, {sum(counts.values()) - counts['unavailable']} payloads", dict(counts))


if __name__ == "__main__":
    for directory, lane, outcome in replay(Path.home() / ".claude/pr-review-sweep/runs",
                                           Path.home() / "Developer/news.co.uk"):
        print(directory.parent.name, directory.name, lane["head"][:9], outcome)
