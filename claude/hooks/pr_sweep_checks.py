"""Validate the exact review bytes before issuing a receipt and before posting."""
import json
import re
from pathlib import Path


def require(ok, message):
    if not ok:
        raise ValueError(message)


def right_hunks(diff):
    result = {}
    path = None
    remaining = 0
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            path, remaining = None, 0
        elif line.startswith("+++ ") and not remaining:
            path = line[4:].split("\t")[0]
            if path.startswith('"'):
                path = json.loads(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), path))
                path = path.encode("latin1").decode("utf8")
            path = path.removeprefix("b/")
        elif line.startswith("@@ "):
            match = re.match(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", line)
            require(path and match, "invalid diff hunk")
            start = int(match[1])
            remaining = int(match[2] or 1)
            result.setdefault(path, []).append((start, start + remaining))
        elif remaining and line.startswith((" ", "+")):
            remaining -= 1
    return result


def validate(lane, name, data, hunks=None):
    require(not lane.get("draft"), "draft PR")
    require(isinstance(data, dict) and isinstance(data.get("body", ""), str), "invalid body")
    body = data.get("body", "").strip()
    if name != "payload.json":
        require(set(data) == {"body"} and body, "invalid reply")
        require(any(name == f"reply-{t['reply_to']}.json" for t in lane["threads"]), "unknown thread")
        return
    require(lane["mode"] != "replies", "unexpected review in replies mode")
    require(set(data) <= {"body", "comments", "commit_id", "event"}, "unexpected review fields")
    require(data["commit_id"] == lane["head"], "wrong commit")
    comments = data.get("comments", [])
    require(isinstance(comments, list), "invalid comments")
    if lane["mode"] == "reapprove":
        require(not comments and not body and data["event"] == "APPROVE", "invalid re-approval")
    lights = ("🔴 **Change requested:**", "🟡 **Suggestion:**", "🟢 **Good:**")
    counts = [0, 0, 0]
    for c in comments:
        require(set(c) <= {"body", "path", "line", "side", "start_line", "start_side"}, "unexpected comment fields")
        require(c["body"].startswith(lights), "missing traffic light")
        colour = next(i for i, light in enumerate(lights) if c["body"].startswith(light))
        counts[colour] += 1
        require(c["body"][len(lights[colour]):].strip(), "empty finding")
        end = c["line"]
        start = c.get("start_line", end)
        require(type(start) is int and type(end) is int and 0 < start <= end, "invalid lines")
        require(c["side"] == "RIGHT" and c.get("start_side", "RIGHT") == "RIGHT", "wrong side")
        require(("start_line" in c) == ("start_side" in c) and ("start_line" not in c or start < end), "invalid range")
        if hunks is not None:
            require(any(a <= start <= end < b for a, b in hunks.get(c["path"], [])),
                    f"{c['path']}:{start}-{end} outside a single RIGHT hunk")
    red, yellow, green = counts
    require(data["event"] in ("APPROVE", "REQUEST_CHANGES"), "invalid verdict")
    if data["event"] == "APPROVE":
        require(not red and "🔴" not in body, "approval with blocker")
    else:
        require(body and (red or "🔴" in body or re.search(r"#(?:discussion_r|pullrequestreview-|issuecomment-)\d+", body)),
                "change request needs a blocker or a link to the unresolved thread")
    wiki = lane["repo"] == "ncu-commercial-wiki"
    require(green <= (3 if wiki else 1), "too many green comments")
    if wiki:
        rfc = any(c["path"].startswith("architecture/rfcs/") for c in comments)
        require(red + yellow <= (5 if rfc else 8), "too many inline findings")


def check_files(repo, pr, files, diff):
    hunks = right_hunks(diff)
    for name in files:
        f = Path(name)
        if "pr-review-sweep" not in f.parts or "runs" not in f.parts:
            continue
        lane = json.loads((f.parent / "lane.json").read_text())
        require(repo == "newsuk/" + lane["repo"] and str(lane["n"]) == pr, "wrong target")
        require(f.resolve() == f.absolute() and f.parent == Path(lane["dir"]), "wrong lane")
        validate(lane, f.name, json.loads(f.read_text()), hunks)


if __name__ == "__main__":
    import sys
    try:
        check_files(sys.argv[1], sys.argv[2], sys.argv[4:], Path(sys.argv[3]).read_text())
    except (ValueError, KeyError, TypeError, OSError, AttributeError) as e:
        sys.exit(f"pr-check: {e}")
