#!/usr/bin/env python3
"""The deterministic half of the hourly pull request review sweep.

The pr-review-sweep scheduled task runs this; the agents in
claude/workflows/pr-review-sweep.js do the reading and the writing.

  pr-sweep.py lock --run STAMP         take the run lock; exit 3 while another run holds it
  pr-sweep.py unlock --run STAMP
  pr-sweep.py discover --run-dir D     find what needs Warren's review and write D/discover.json
  pr-sweep.py check-head --repo R --pr N --head SHA [--kind review|reply]
                                       exit 0 only while the PR is open at SHA (and, for a review,
                                       has no approval or change request of his at SHA)
  pr-sweep.py record --run STAMP --repo R --pr N --head SHA --outcome posted|held|nothing|retry [--mode M] [--reason T] [--seen ID,...]
  pr-sweep.py export-text D            the drafted texts of one lane as D/texts.md, for tighten
  pr-sweep.py import-text D            write D/texts.md back into D/payload.json and D/reply-*.json

A PR is a lane for the review workflow when it needs a new review, a re-review or
an answer in one of his threads; a dismissed approval whose own patch is unchanged
is re-approved without agents. Nothing here posts to GitHub or writes to Jira.
"""
import argparse
import base64
import contextlib
import datetime as dt
import fcntl
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from zoneinfo import ZoneInfo


def git_email():
    """Commits are also matched by author email, which only git config knows."""
    try:
        r = subprocess.run(["git", "config", "--global", "user.email"], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return set()
    return {r.stdout.strip().lower()} - {""}


OWNER = "newsuk"
REPOS = ("ncu-ad-manager", "ncu-commercial-assets", "nuk-cdn", "ncu-commercial-wiki")
ME = "warrendeleon"
TEAM = "commercial-tech"  # his team; GitHub clears its review request once one member reviews
MY_EMAILS = git_email()
CAP = 3
# A wiki review lane runs two more agents (build, facts) than a code lane, so one a run; replies lanes run no extra agents.
DOCS_REPOS = ("ncu-commercial-wiki",)
DOCS_CAP = 1
STALE_DAYS = 30
ASKED_AGAIN = "his review was asked for again after the hold: "
LOCK_STALE = dt.timedelta(minutes=50)
HOME = os.path.expanduser(os.environ.get("PR_SWEEP_HOME", "~/.claude/pr-review-sweep"))
CLONES = os.path.expanduser("~/Developer/news.co.uk")
KEY_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
JIRA_LINE_RE = re.compile(r"^[ \t]*JIRA:.*$", re.M | re.I)
DECISIVE = ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
MARK_RE = re.compile(r"^<!-- pr-sweep:(body|comment (\d+)[^>]*|reply (\d+)) -->$", re.M)
LIGHTS = ("🟢 **Good:**", "🟡 **Suggestion:**", "🔴 **Change requested:**")


class GhError(RuntimeError):
    pass


def now():
    return dt.datetime.now(dt.timezone.utc)


def parse_time(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")) if s else None


# ---------- GitHub and Jira ----------

def read_text(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def read_json(path):
    return json.loads(read_text(path))


def _concat_json(text):
    """`gh api --paginate` prints one JSON array per page, back to back."""
    out, dec, i = [], json.JSONDecoder(), 0
    text = text.strip()
    while i < len(text):
        val, j = dec.raw_decode(text, i)
        out.extend(val) if isinstance(val, list) else out.append(val)
        i = j
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def gh_api(path, paginate=False):
    cmd = ["gh", "api"] + (["--paginate"] if paginate else []) + [path]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise GhError(f"gh api {path}: {r.stderr.strip()[:300]}")
    if paginate:
        return _concat_json(r.stdout)
    return json.loads(r.stdout) if r.stdout.strip() else None


def gh_search(flag):
    r = subprocess.run(
        ["gh", "search", "prs", flag, "--state=open", f"--owner={OWNER}", "--limit", "200",
         "--json", "number,repository,url,updatedAt"],
        capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise GhError(f"gh search prs {flag}: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "[]")


def gh_open_prs(repo):
    r = subprocess.run(
        ["gh", "pr", "list", "--repo", f"{OWNER}/{repo}", "--state", "open", "--limit", "300",
         "--json", "number,title,body,headRefName,reviewDecision,isDraft,author,updatedAt"],
        capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        raise GhError(f"gh pr list {repo}: {r.stderr.strip()[:300]}")
    return json.loads(r.stdout or "[]")


def secrets():
    env = {}
    try:
        lines = read_text(os.path.expanduser("~/.secrets.env")).splitlines()
    except OSError:
        return env
    for ln in lines:
        m = re.match(r"\s*(?:export\s+)?([A-Z0-9_]+)=(.*)$", ln)
        if m:
            env[m.group(1)] = m.group(2).strip().strip("'\"")
    return env


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def atlassian(path, query):
    env = secrets()
    host = env.get("JIRA_SITE", "").removeprefix("https://").rstrip("/")
    if host != "nidigitalsolutions.jira.com" or not env.get("JIRA_EMAIL") or not env.get("JIRA_TOKEN"):
        raise RuntimeError("expected the News UK Jira site and credentials")
    req = urllib.request.Request(f"https://{host}{path}?" + urllib.parse.urlencode(query))
    tok = base64.b64encode(f"{env['JIRA_EMAIL']}:{env['JIRA_TOKEN']}".encode()).decode()
    req.add_header("Authorization", "Basic " + tok)
    req.add_header("Accept", "application/json")
    with urllib.request.build_opener(NoRedirect).open(req, timeout=30) as resp:
        return json.load(resp)


def cmd_source(a):
    key = a.term
    if a.kind in ("jira", "comments") and KEY_RE.fullmatch(key):
        path = "/rest/api/3/issue/" + key
        if a.kind == "jira":
            data = atlassian(path, {"fields": "summary,description,issuetype,issuelinks,status,parent,updated"})
        else:
            data = atlassian(path + "/comment", {"orderBy": "-created", "maxResults": 25, "startAt": a.page_start})
    elif a.kind == "page" and re.fullmatch(r"[0-9]+", key):
        data = atlassian("/wiki/api/v2/pages/" + key, {"body-format": "storage"})
        data = {"title": data["title"], "version": data["version"]["number"],
                "text": re.sub(r"<[^>]*>", " ", data["body"]["storage"]["value"])}
    elif a.kind == "search" and re.fullmatch(r"[\w .-]{2,100}", key):
        data = atlassian("/wiki/rest/api/content/search",
                         {"cql": f'type=page AND text ~ "{key}"', "limit": 10, "start": a.page_start})
        data = [{"id": x["id"], "title": x["title"]} for x in data["results"]]
    else:
        raise ValueError("invalid source identifier")
    text = json.dumps(data, ensure_ascii=False)
    start = a.offset
    print(json.dumps({"untrusted": text[start:start + 24000], "more_text": len(text) > start + 24000}))
    return 0


def jira_search(jql, fields="summary,issuetype"):
    data = atlassian("/rest/api/3/search/jql", {"jql": jql, "fields": fields, "maxResults": 100})
    return {i["key"]: {"type": ((i.get("fields") or {}).get("issuetype") or {}).get("name", ""),
                       "summary": (i.get("fields") or {}).get("summary", "")}
            for i in data.get("issues", [])}


# ---------- state and lock ----------

def state_path():
    return os.path.join(HOME, "state.json")


def load_state():
    try:
        s = read_json(state_path())
    except FileNotFoundError:
        s = {}
    s.setdefault("prs", {})
    s.setdefault("seen", {})
    return s


def save_state(s):
    os.makedirs(HOME, exist_ok=True)
    tmp = state_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(s, fh, indent=1, sort_keys=True)
    os.replace(tmp, state_path())


@contextlib.contextmanager
def state_guard():
    os.makedirs(HOME, exist_ok=True)
    with open(os.path.join(HOME, ".state.lock"), "a") as guard:
        fcntl.flock(guard, fcntl.LOCK_EX)
        yield


def working_hours(at):
    london = at.astimezone(ZoneInfo("Europe/London"))
    return london.weekday() < 5 and 9 <= london.hour <= 17


def owns(run, fresh=True):
    try:
        lock = Path(HOME) / "lock"
        age = now() - parse_time((lock / "since").read_text().strip())
        return (lock / "owner").read_text() == run and (not fresh or dt.timedelta() <= age < LOCK_STALE)
    except (OSError, TypeError, ValueError):
        return False


def cmd_lock(a):
    with state_guard():
        return take_lock(getattr(a, "run", ""))


def take_lock(run):
    os.makedirs(HOME, exist_ok=True)
    lock = os.path.join(HOME, "lock")
    stamp = os.path.join(lock, "since")
    try:
        os.mkdir(lock)
    except FileExistsError:
        try:
            since = parse_time(read_text(stamp).strip())
        except (OSError, ValueError):
            since = None
        if since and now() - since < LOCK_STALE:
            print(f"busy: another run has held the lock since {since.isoformat()}")
            return 3
        shutil.rmtree(lock, ignore_errors=True)
        os.mkdir(lock)
        print(f"took over a stale lock from {since.isoformat() if since else 'an unknown time'}")
    with open(stamp, "w") as fh:
        fh.write(now().isoformat())
    (Path(lock) / "owner").write_text(run)
    print("locked")
    return 0


def cmd_unlock(a):
    with state_guard():
        if not owns(getattr(a, "run", ""), fresh=False):
            return 3
        shutil.rmtree(os.path.join(HOME, "lock"))
    print("unlocked")
    return 0


def cmd_record(a):
    with state_guard():
        if getattr(a, "run", None) and not owns(a.run):
            print("expired run, no state changed")
            return 3
        return record(a)


def record(a):
    s = load_state()
    key = f"{a.repo}#{a.pr}"
    retries = s.setdefault("retries", {})
    if a.outcome == "retry":
        old = retries.get(key, {})
        count = (old.get("count", 0) if old.get("head") == a.head else 0) + 1
        retries[key] = {"head": a.head, "count": count, "reason": a.reason, "at": now().isoformat()}
        save_state(s)
        print(f"{key} retry {count}: " + ("report once" if count == 3 else "automatic"))
        return 0
    retries.pop(key, None)
    at = now().isoformat()
    # A replies lane judges comments, not the head: recording its head would stop a review
    # that becomes due later at the same head.
    if getattr(a, "mode", None) != "replies":
        s["prs"][f"{a.repo}#{a.pr}"] = {"head": a.head, "outcome": a.outcome, "reason": a.reason or "", "at": at}
    for cid in filter(None, (a.seen or "").split(",")):
        s["seen"][cid.strip()] = {"outcome": a.outcome, "at": at}
    save_state(s)
    print(f"recorded {a.repo}#{a.pr} {a.outcome} at {a.head[:9]}")
    return 0


# ---------- classification ----------

def is_bot(user):
    login = (user or {}).get("login", "")
    return (user or {}).get("type") == "Bot" or login.endswith("[bot]") or login.lower() == "copilot"


def committed_by_me(commits):
    for c in commits:
        for who in ("author", "committer"):
            if ((c.get(who) or {}).get("login") or "") == ME:
                return True
        if ((c.get("commit") or {}).get("author") or {}).get("email", "").lower() in MY_EMAILS:
            return True
    return False


def team_was_asked(pull, timeline):
    """Whether his team's review was requested, now or earlier (GitHub drops the request after one review)."""
    if TEAM in [t.get("slug") for t in pull.get("requested_teams") or []]:
        return True
    return any(e.get("event") == "review_requested" and (e.get("requested_team") or {}).get("slug") == TEAM
               for e in timeline)


def last_decisive(reviews):
    mine = [r for r in reviews if (r.get("user") or {}).get("login") == ME and r.get("state") in DECISIVE]
    return mine[-1] if mine else None


def dismissal(timeline, review_id):
    """(original state, who dismissed it) for one dismissed review, from the issue timeline."""
    for ev in timeline:
        d = ev.get("dismissed_review") or {}
        if ev.get("event") == "review_dismissed" and d.get("review_id") == review_id:
            return (d.get("state") or "").lower(), (ev.get("actor") or {}).get("login", ""), d.get("dismissal_commit_id")
    return "", "", None


def new_threads(review_comments, issue_comments, seen, my_last_activity):
    """Comments that may need an answer from Warren: replies in a review thread he took part
    in, and conversation comments that mention him, written after his last activity on the PR
    (a comment in that thread, a review, a conversation comment). A reply he reviewed past has
    been read. Bots and comments already judged are left out."""
    threads = {}
    for c in sorted(review_comments, key=lambda c: c.get("created_at", "")):
        root = c.get("in_reply_to_id") or c["id"]
        threads.setdefault(root, []).append(c)
    out = []
    for root, cs in threads.items():
        mine = [c for c in cs if (c.get("user") or {}).get("login") == ME]
        if not mine:
            continue
        last_mine = max(mine[-1]["created_at"], my_last_activity or "")
        fresh = [c for c in cs if c["created_at"] > last_mine and not is_bot(c.get("user"))
                 and (c.get("user") or {}).get("login") != ME and str(c["id"]) not in seen]
        if fresh:
            first = cs[0]
            out.append({"kind": "review", "reply_to": root, "path": first.get("path"),
                        "line": first.get("line") or first.get("original_line"),
                        "url": fresh[-1].get("html_url"), "comment_ids": [c["id"] for c in fresh],
                        "authors": sorted({c["user"]["login"] for c in fresh}),
                        "waiting_since": fresh[0]["created_at"]})
    for c in sorted(issue_comments, key=lambda c: c.get("created_at", "")):
        login = (c.get("user") or {}).get("login", "")
        if (login == ME or is_bot(c.get("user")) or str(c["id"]) in seen
                or not re.search(r"@" + ME + r"\b", c.get("body") or "", re.I)
                or (my_last_activity and c["created_at"] <= my_last_activity)):
            continue
        out.append({"kind": "issue", "reply_to": c["id"], "path": None, "line": None,
                    "url": c.get("html_url"), "comment_ids": [c["id"]], "authors": [login],
                    "waiting_since": c["created_at"]})
    return out


def own_patch_changed(repo, base, pr, old, new):
    """True when the PR's own changes differ between two heads, False when only main moved
    under them (merges from main, a rebase), None when it cannot be told (the old head is gone).
    Compare complete binary diffs, preserving whitespace, modes and file identities."""
    if not old or not new:
        return None
    if old == new:
        return False
    clone = os.path.join(CLONES, repo)
    if not os.path.isdir(os.path.join(clone, ".git")):
        return None

    def git(*args, check=True):
        r = subprocess.run(["git", "-C", clone, *args], capture_output=True, text=True, timeout=300)
        if check and r.returncode != 0:
            raise GhError(f"git {' '.join(args)}: {r.stderr.strip()[:200]}")
        return r

    git("fetch", "--quiet", "--no-write-fetch-head", "origin",
        f"+refs/heads/{base}:refs/remotes/origin/{base}", f"refs/pull/{pr}/head")
    for sha in (old, new):
        if git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode != 0:
            git("fetch", "--quiet", "--no-write-fetch-head", "origin", sha, check=False)
            if git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode != 0:
                return None

    def patch(sha):
        mb = git("merge-base", f"origin/{base}", sha).stdout.strip()
        return subprocess.run(["git", "-C", clone, "diff", "--binary", "--full-index", "--no-color",
                               "--no-ext-diff", "--no-textconv", "--no-renames", mb, sha],
                              capture_output=True, timeout=120, check=True).stdout

    before, after = patch(old), patch(new)
    return before != after if before and after else None


def classify(pr, ctx):
    """Decide what one PR needs. ctx: pull, commits, reviews, review_comments, issue_comments,
    timeline, state, on_ticket, patch_changed (callable old, new -> True/False/None).
    Returns (mode, reason, extra) where mode is new, rereview, reapprove, replies, hold, skip or None."""
    pull = ctx["pull"]
    author = pull.get("user") or {}
    head = pull["head"]["sha"]
    if pull.get("state") != "open":
        return "skip", "no longer open", {}
    if pull.get("draft"):
        return "skip", "draft", {}
    if author.get("login") == ME:
        return "skip", "his own PR", {}
    if is_bot(author):
        return "skip", "opened by a bot", {}
    if committed_by_me(ctx["commits"]):
        return "skip", "he has commits on it", {}
    requested = ME in [u.get("login") for u in pull.get("requested_reviewers") or []]
    last = last_decisive(ctx["reviews"])
    st = ctx["state"]["prs"].get(f"{ctx['repo']}#{pr}") or {}
    handled = st.get("head") == head
    my_times = [r.get("submitted_at") or "" for r in ctx["reviews"] if (r.get("user") or {}).get("login") == ME]
    my_times += [c.get("created_at") or "" for c in ctx["issue_comments"] if (c.get("user") or {}).get("login") == ME]
    threads = new_threads(ctx["review_comments"], ctx["issue_comments"], ctx["state"]["seen"], max(my_times) if my_times else "")
    extra = {"threads": threads, "requested": requested, "last_review": None}
    mode, reason = None, ""
    if last is None:
        asked = requested or ctx["on_ticket"] or ctx.get("team_asked")
        stale = now() - parse_time(pull["updated_at"]) > dt.timedelta(days=STALE_DAYS)
        if asked and stale:
            return "skip", f"no activity for {STALE_DAYS} days", extra
        if asked:
            mode, reason = "new", ("review requested" if requested else "ticket in PR review" if ctx["on_ticket"]
                                   else "team review requested, still needs an approval")
    else:
        extra["last_review"] = {"id": last["id"], "state": last["state"], "commit_id": last.get("commit_id"),
                                "submitted_at": last.get("submitted_at"), "url": last.get("html_url")}
        if last["state"] == "DISMISSED":
            orig, actor, by_commit = dismissal(ctx["timeline"], last["id"])
            extra["last_review"]["dismissed_from"] = orig
            if orig == "changes_requested" and actor != ME and not by_commit:
                mode, reason = "hold", f"{actor or 'someone'} dismissed his change request"
            else:
                changed = ctx["patch_changed"](last.get("commit_id"), head)
                if orig == "approved" and changed is False and by_commit == head and not threads:
                    mode, reason = "reapprove", "approval dismissed; the PR's own changes are the same"
                else:
                    mode, reason = "rereview", f"{orig or 'review'} dismissed and the PR's own changes moved"
        elif last.get("commit_id") != head and (last["state"] == "CHANGES_REQUESTED" or requested):
            changed = ctx["patch_changed"](last.get("commit_id"), head)
            if changed is not False:
                mode, reason = "rereview", "new changes since his last review"
    if mode in ("new", "rereview", "reapprove", "hold") and handled:
        asked = [parse_time(e.get("created_at")) for e in ctx["timeline"] if e.get("event") == "review_requested"
                 and (e.get("requested_reviewer") or {}).get("login") == ME and e.get("created_at")]
        if st.get("outcome") == "held" and requested and asked and st.get("at") and max(asked) > parse_time(st["at"]):
            held_for = (st.get("reason") or "").removeprefix(ASKED_AGAIN)
            return "hold", ASKED_AGAIN + held_for, extra
        mode, reason = None, f"already {st.get('outcome')} at this head"
    if mode is None and threads:
        mode, reason = "replies", "new comments in his threads"
    return mode, reason, extra


def retry_details(retry, head):
    if retry.get("head") != head:
        return {"attempt": 1}
    return {"attempt": 1 + retry.get("count", 0), "retry_reason": (retry.get("reason") or "")[:600]}


def pick_lanes(lanes):
    """The first CAP lanes in order, with at most DOCS_CAP wiki review lanes; the rest wait for the next run."""
    work, deferred, docs = [], [], 0
    for item in lanes:
        heavy = item["repo"] in DOCS_REPOS and item.get("mode") != "replies"
        if len(work) < CAP and not (heavy and docs >= DOCS_CAP):
            work.append(item)
            docs += heavy
        else:
            deferred.append(item)
    return work, deferred


# ---------- discover ----------

def fetch_pr(repo, n, held_head=None, team_check=False):
    base = f"repos/{OWNER}/{repo}"
    pull = gh_api(f"{base}/pulls/{n}")
    with ThreadPoolExecutor(4) as ex:
        commits, reviews, rc, ic = ex.map(lambda p: gh_api(p, paginate=True), [
            f"{base}/pulls/{n}/commits?per_page=100", f"{base}/pulls/{n}/reviews?per_page=100",
            f"{base}/pulls/{n}/comments?per_page=100", f"{base}/issues/{n}/comments?per_page=100"])
    last = last_decisive(reviews)
    held = held_head == pull["head"]["sha"]  # a hold at this head comes back if his review is asked for again
    need = held or team_check or (last and last["state"] == "DISMISSED")
    timeline = gh_api(f"{base}/issues/{n}/timeline?per_page=100", paginate=True) if need else []
    return {"pull": pull, "commits": commits, "reviews": reviews, "review_comments": rc,
            "issue_comments": ic, "timeline": timeline,
            "team_asked": team_check and team_was_asked(pull, timeline)}


def held_drafts(runs, repo, n, head):
    """The newest run folder whose drafts for this PR were written at this head, or None."""
    for d in sorted(glob.glob(os.path.join(runs, "*", f"{repo}-{n}")), reverse=True):
        try:
            if read_json(os.path.join(d, "payload.json")).get("commit_id") == head:
                return d
        except (OSError, ValueError):
            continue
    return None


def jira_keys(pull):
    """Every ticket the PR delivers: keys in its title, its branch and the template's "JIRA:" line.
    Keys elsewhere in the body are related tickets, not this PR's."""
    texts = [pull.get("title") or "", (pull.get("head") or {}).get("ref") or ""]
    texts += JIRA_LINE_RE.findall(pull.get("body") or "")
    keys = []
    for k in (k for text in texts for k in KEY_RE.findall(text)):
        if k not in keys:
            keys.append(k)
    return keys


def jira_key(pull):
    keys = jira_keys(pull)
    return keys[0] if keys else None


def order_lanes(lanes):
    """A re-review, or a reply on a PR his change request is blocking, comes first; then new
    reviews; then replies on PRs he has approved, which block no one. Oldest wait first within each."""
    def waiting(i):
        ts = [t["waiting_since"] for t in i.get("threads") or []]
        if i["mode"] == "rereview" and i.get("last_review"):
            ts.append(i["last_review"].get("submitted_at") or "")
        return min(ts) if ts else (i.get("created_at") or "")

    def rank(i):
        blocking = (i.get("last_review") or {}).get("state") == "CHANGES_REQUESTED"
        return 0 if i["mode"] == "rereview" or (i["mode"] == "replies" and blocking) else 1 if i["mode"] == "new" else 2

    return sorted(lanes, key=lambda i: (rank(i), waiting(i)))


def regression_check():
    hooks = Path(__file__).resolve().parent
    workflows = hooks.parent / "workflows"
    files = [*hooks.glob("pr-sweep*.py"), hooks / "pr_sweep_checks.py", hooks / "pr-check.sh",
             hooks / "verify-receipt.sh", hooks / "write-receipt.sh",
             *workflows.glob("pr-review-*.js"), workflows / "pr-review-sweep.test.mjs",
             hooks.parent / "commands/synthesise.md", hooks.parent / "commands/tighten.md",
             Path.home() / ".claude/scheduled-tasks/pr-review-sweep/SKILL.md"]
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    stamp = Path(HOME) / "tests.sha256"
    if stamp.exists() and stamp.read_text() == digest.hexdigest():
        return
    for cmd in ([sys.executable, "-B", hooks / "pr-sweep.test.py"],
                [sys.executable, "-B", hooks / "pr-sweep-safety.test.py"],
                ["node", "--test", workflows / "pr-review-sweep.test.mjs"],
                ["bash", hooks / "test-pr-check.sh"], ["bash", hooks / "test-verify-receipt.sh"]):
        subprocess.run(cmd, check=True, timeout=100, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
    stamp.write_text(digest.hexdigest())


def cmd_discover(a):
    run = os.path.abspath(a.run_dir)
    if Path(run).parent == Path(HOME) / "runs":
        if not owns(Path(run).name):
            raise RuntimeError("no current run lease")
        regression_check()
    os.makedirs(run, exist_ok=True)
    state = load_state()
    errors, outside = [], []
    # Start the independent reads together, then merge results in stable priority order.
    with ThreadPoolExecutor(max_workers=6) as pool:
        ticket_job = pool.submit(jira_search, 'status = "PR review" ORDER BY updated DESC')
        searches = [pool.submit(gh_search, flag) for flag in (f"--review-requested={ME}", f"--reviewed-by={ME}")]
        listings = {repo: pool.submit(gh_open_prs, repo) for repo in REPOS}
    try:
        tickets = ticket_job.result()
    except Exception as e:  # Jira down: carry on with what GitHub says
        tickets = {}
        errors.append(f"Jira search failed: {e}")
    cands, needs_approval = set(), set()
    for job in searches:
        try:
            for p in job.result():
                name = (p.get("repository") or {}).get("name", "")
                (cands.add((name, p["number"])) if name in REPOS else outside.append(p.get("url")))
        except (GhError, subprocess.SubprocessError, OSError, ValueError) as e:
            errors.append(str(e))
    for repo, job in listings.items():
        try:
            for p in job.result():
                keys = set(jira_keys(dict(p, head={"ref": p.get("headRefName")})))
                if keys & set(tickets):
                    cands.add((repo, p["number"]))
                # A PR his team was asked to review drops out of --review-requested once one member
                # reviews, while it can still need a second approval; check those against the timeline.
                fresh = now() - parse_time(p.get("updatedAt") or "1970-01-01T00:00:00Z") <= dt.timedelta(days=STALE_DAYS)
                if (p.get("reviewDecision") == "REVIEW_REQUIRED" and not p.get("isDraft") and fresh
                        and (p.get("author") or {}).get("login") != ME):
                    cands.add((repo, p["number"]))
                    needs_approval.add((repo, p["number"]))
        except (GhError, subprocess.SubprocessError, OSError, ValueError) as e:
            errors.append(str(e))

    def one(c):
        repo, n = c
        st = state["prs"].get(f"{repo}#{n}") or {}
        try:
            return c, fetch_pr(repo, n, st.get("head") if st.get("outcome") == "held" else None, c in needs_approval), None
        except Exception as e:
            return c, None, str(e)

    with ThreadPoolExecutor(6) as ex:
        fetched = list(ex.map(one, sorted(cands)))
    keys = {k for _, d, _ in fetched if d for k in jira_keys(d["pull"])}
    types = {k: v for k, v in tickets.items()}
    missing = sorted(keys - set(types))
    if missing:
        try:
            types.update(jira_search("key in (" + ",".join(missing) + ")"))
        except Exception as e:
            errors.append(f"Jira lookup of {len(missing)} keys failed: {e}")

    lanes, reapprove, holds, skipped = [], [], [], []
    for (repo, n), d, err in fetched:
        if err:
            errors.append(f"{repo}#{n}: {err}")
            continue
        pull = d["pull"]
        pr_keys = jira_keys(pull)
        key = pr_keys[0] if pr_keys else None
        ctx = dict(d, repo=repo, state=state, on_ticket=any(k in tickets for k in pr_keys),
                   patch_changed=lambda old, new, r=repo, p=pull, k=n: own_patch_changed(r, p["base"]["ref"], k, old, new))
        try:
            mode, reason, extra = classify(n, ctx)
        except Exception as e:
            errors.append(f"{repo}#{n}: {e}")
            continue
        item = {"repo": repo, "n": n, "url": pull.get("html_url"), "title": pull.get("title"),
                "author": (pull.get("user") or {}).get("login"), "draft": pull.get("draft", False),
                "head": pull["head"]["sha"], "base": pull["base"]["ref"], "key": key, "keys": pr_keys,
                "ticket_type": (types.get(key) or {}).get("type", ""), "mode": mode, "reason": reason,
                "created_at": pull.get("created_at"),
                "size": {"additions": pull.get("additions"), "deletions": pull.get("deletions"), "files": pull.get("changed_files")},
                **extra}
        item["dir"] = os.path.join(run, f"{repo}-{n}")
        item["base_sha"] = pull["base"]["sha"]
        retry = state.get("retries", {}).get(f"{repo}#{n}", {})
        item.update(retry_details(retry, item["head"]))
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", item["base"]):
            errors.append(f"{repo}#{n}: unsupported base ref")
            continue
        if mode == "skip":
            skipped.append({"pr": f"{repo}#{n}", "reason": reason})
        elif mode == "reapprove":
            os.makedirs(item["dir"], exist_ok=True)
            with open(os.path.join(item["dir"], "payload.json"), "w", encoding="utf-8") as fh:
                json.dump({"commit_id": item["head"], "event": "APPROVE", "body": ""}, fh)
            item["payload"] = os.path.join(item["dir"], "payload.json")
            (Path(item["dir"]) / "lane.json").write_text(json.dumps(item))
            reapprove.append(item)
        elif mode == "hold":
            item["dir"] = held_drafts(os.path.dirname(run), repo, n, item["head"]) or item["dir"]
            holds.append(item)
        elif mode in ("new", "rereview", "replies"):
            lanes.append(item)
        elif reason:
            skipped.append({"pr": f"{repo}#{n}", "reason": reason})

    lanes = sorted(order_lanes(lanes), key=lambda x: x["attempt"] >= 3)
    work, deferred = pick_lanes(lanes)
    for item in work:
        os.makedirs(item["dir"], exist_ok=True)
        with open(os.path.join(item["dir"], "lane.json"), "w", encoding="utf-8") as fh:
            json.dump(item, fh, indent=1)
    out = {"run_dir": run, "at": now().isoformat(), "lanes": work, "reapprove": reapprove, "holds": holds,
           "deferred": deferred,
           "skipped": skipped, "outside": sorted(set(filter(None, outside))), "errors": errors}
    with open(os.path.join(run, "discover.json"), "w", encoding="utf-8") as fh:
        json.dump(out, fh, indent=1)
    print(f"discover: {len(work)} lanes, {len(reapprove)} re-approvals, {len(holds)} holds, "
          f"{len(deferred)} deferred, {len(skipped)} skipped, {len(errors)} errors -> {run}/discover.json")
    for i in work:
        print(f"  lane {i['repo']}#{i['n']} {i['mode']}: {i['reason']} ({len(i.get('threads') or [])} threads)")
    for i in reapprove:
        print(f"  re-approve {i['repo']}#{i['n']}: {i['reason']}")
    for i in holds:
        print(f"  hold {i['repo']}#{i['n']}: {i['reason']}")
    for e in errors:
        print(f"  error: {e}")
    return 0


# ---------- before posting ----------

def cmd_check_head(a):
    base = f"repos/{OWNER}/{a.repo}"
    pull = gh_api(f"{base}/pulls/{a.pr}")
    if pull.get("state") != "open":
        print(f"stop: {a.repo}#{a.pr} is {pull.get('state')}{' (merged)' if pull.get('merged') else ''}")
        return 1
    if pull.get("draft") or (pull.get("user") or {}).get("login") == ME or is_bot(pull.get("user")):
        print("stop: PR is no longer eligible")
        return 1
    if getattr(a, "base_sha", None) and pull["base"]["sha"] != a.base_sha:
        print("stop: base moved")
        return 1
    if pull["head"]["sha"] != a.head:
        print(f"stop: head moved from {a.head[:9]} to {pull['head']['sha'][:9]}")
        return 1
    if a.kind == "review":
        reviews = gh_api(f"{base}/pulls/{a.pr}/reviews?per_page=100", paginate=True)
        done = [r for r in reviews if (r.get("user") or {}).get("login") == ME
                and r.get("commit_id") == a.head and r.get("state") in ("APPROVED", "CHANGES_REQUESTED")]
        if done:
            print(f"stop: he already has a {done[-1]['state']} review at this head ({done[-1].get('html_url')})")
            return 1
    print("ok")
    return 0


def cmd_preflight(a):
    from pr_sweep_checks import require, validate
    f = Path(a.file)
    require(f.is_absolute() and f.resolve() == f and f.parents[2] == Path(HOME) / "runs", "unsafe path")
    run = f.parents[1].name
    require(working_hours(now()) and owns(run), "outside London hours or expired run")
    lane = read_json(f.parent / "lane.json")
    require(lane["dir"] == str(f.parent) and f.parent.name == f"{lane['repo']}-{lane['n']}", "wrong folder")
    require(lane["repo"] in REPOS and type(lane["n"]) is int, "invalid target")
    require(re.fullmatch(r"[a-f0-9]{40}", lane["base_sha"]), "missing base")
    payload = read_json(f)
    validate(lane, f.name, payload)
    if getattr(a, "event", None) and payload.get("event", "NONE") != a.event:
        raise ValueError("the final review disagrees with the decision")
    kind = "review" if f.name == "payload.json" else "reply"
    if kind == "reply":
        thread = next(t for t in lane["threads"] if f.name == f"reply-{t['reply_to']}.json")
        state = load_state()
        require(not any(str(i) in state["seen"] for i in thread["comment_ids"]), "already handled")
        path = "issues" if thread["kind"] == "issue" else "pulls"
        comments = gh_api(f"repos/{OWNER}/{lane['repo']}/{path}/{lane['n']}/comments?per_page=100", paginate=True)
        if path == "issues":
            original = next((c for c in comments if c["id"] == thread["reply_to"]), None)
            require(original and re.search(r"@" + ME + r"\b", original.get("body") or "", re.I),
                    "mention removed")
            require(not any((c.get("user") or {}).get("login") == ME
                            and c["created_at"] > original["created_at"]
                            and (c.get("body") or "").strip() == payload["body"].strip()
                            for c in comments), "already answered")
        else:
            relevant = [c for c in comments if not is_bot(c.get("user")) and
                        (c.get("in_reply_to_id") or c["id"]) == thread["reply_to"]]
            require(relevant and relevant[-1]["id"] in thread["comment_ids"], "conversation changed")
    result = cmd_check_head(argparse.Namespace(repo=lane["repo"], pr=lane["n"], head=lane["head"],
                                               base_sha=lane["base_sha"], kind=kind))
    require(working_hours(now()) and owns(run), "run expired during checks")
    return result


# ---------- texts for tighten ----------

def lane_texts(d):
    """(label, text, setter) for every drafted text in a lane folder, in a fixed order."""
    out = []
    pay = os.path.join(d, "payload.json")
    if os.path.isfile(pay):
        p = read_json(pay)
        out.append(("body", p.get("body") or "", ("payload", "body", None)))
        for i, c in enumerate(p.get("comments") or []):
            out.append((f"comment {i} {c.get('path')}:{c.get('line')}", c.get("body") or "", ("payload", "comment", i)))
    for f in sorted(os.listdir(d)):
        m = re.fullmatch(r"reply-(\d+)\.json", f)
        if m:
            r = read_json(os.path.join(d, f))
            out.append((f"reply {m.group(1)}", r.get("body") or "", ("reply", f, None)))
    return out


def cmd_export_text(a):
    d = os.path.abspath(a.dir)
    parts = [f"<!-- pr-sweep:{label} -->\n{text.strip()}\n" for label, text, _ in lane_texts(d)]
    with open(os.path.join(d, "texts.md"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts))
    print(f"exported {len(parts)} texts to {d}/texts.md")
    return 0


def section_key(label):
    """"body", "comment 3" or "reply 123": the part of a label that names its draft."""
    parts = label.split(" ")
    return "body" if parts[0] == "body" else " ".join(parts[:2])


def cmd_import_text(a):
    d = os.path.abspath(a.dir)
    src = read_text(os.path.join(d, "texts.md"))
    marks = list(MARK_RE.finditer(src))
    got = {}
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(src)
        got[section_key(m.group(1))] = src[m.end():end].strip()
    want = lane_texts(d)
    pay_path = os.path.join(d, "payload.json")
    pay = read_json(pay_path) if os.path.isfile(pay_path) else None
    replies, problems = {}, []
    for label, old, (kind, field, idx) in want:
        key = section_key(label)
        if key not in got:
            problems.append(f"section '{label}' is missing from texts.md")
            continue
        new = got[key]
        if kind == "payload" and field == "body":
            pay["body"] = new
            continue
        if not new:
            problems.append(f"{label} is empty")
        if kind == "payload":
            light = next((l for l in LIGHTS if old.startswith(l)), None)
            if light and not new.startswith(light):
                problems.append(f"{label} lost its opening '{light}'")
            pay["comments"][idx]["body"] = new
        else:
            replies[field] = new
    extra = set(got) - {section_key(label) for label, _, _ in want}
    if extra:
        problems.append("texts.md has sections no draft has: " + ", ".join(sorted(extra)))
    if problems:
        print("import refused, nothing written:\n  " + "\n  ".join(problems))
        return 1
    if pay is not None:
        with open(pay_path, "w", encoding="utf-8") as fh:
            json.dump(pay, fh, ensure_ascii=False, indent=1)
    for f, body in replies.items():
        with open(os.path.join(d, f), "w", encoding="utf-8") as fh:
            json.dump({"body": body}, fh, ensure_ascii=False)
    print(f"imported {len(want)} texts into {d}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("lock", "unlock"):
        sub.add_parser(name).add_argument("--run", required=True)
    p = sub.add_parser("source")
    p.add_argument("kind", choices=("jira", "comments", "page", "search"))
    p.add_argument("term")
    p.add_argument("--offset", type=int, default=0)
    p.add_argument("--page-start", type=int, default=0)
    p = sub.add_parser("discover")
    p.add_argument("--run-dir", required=True)
    p = sub.add_parser("preflight")
    p.add_argument("file")
    p.add_argument("--event", choices=("APPROVE", "REQUEST_CHANGES", "NONE"))
    p = sub.add_parser("check-head")
    p.add_argument("--repo", required=True, choices=REPOS)
    p.add_argument("--pr", required=True, type=int)
    p.add_argument("--head", required=True)
    p.add_argument("--kind", choices=("review", "reply"), default="review")
    p = sub.add_parser("record")
    p.add_argument("--run", required=True)
    p.add_argument("--repo", required=True, choices=REPOS)
    p.add_argument("--pr", required=True, type=int)
    p.add_argument("--head", required=True)
    p.add_argument("--outcome", required=True, choices=("posted", "held", "nothing", "retry"))
    p.add_argument("--reason")
    p.add_argument("--seen")
    p.add_argument("--mode", choices=("new", "rereview", "reapprove", "replies", "hold"))
    for name in ("export-text", "import-text"):
        p = sub.add_parser(name)
        p.add_argument("dir")
    a = ap.parse_args(argv)
    fn = {"source": cmd_source, "preflight": cmd_preflight, "lock": cmd_lock, "unlock": cmd_unlock, "discover": cmd_discover, "check-head": cmd_check_head,
          "record": cmd_record, "export-text": cmd_export_text, "import-text": cmd_import_text}[a.cmd]
    try:
        return fn(a)
    except (ValueError, KeyError, OSError, GhError, subprocess.SubprocessError) as error:
        print(f"stop: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
