"""Offline sweep tests. The historical checks use only local, archived Git objects."""
import argparse
import contextlib
import datetime as dt
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
fixtures = runpy.run_path(str(HERE / "pr-sweep.test.py"))
ps = fixtures["ps"]
from pr_sweep_checks import right_hunks, validate

HEAD = fixtures["HEAD"]
LANE = dict(head=HEAD, mode="new", repo="ncu-ad-manager", n=123, draft=False, threads=[])
DIFF = "--- a/a.ts\n+++ b/a.ts\n@@ -1 +1,2 @@\n a\n+b\n@@ -11 +12 @@\n-c\n+d\n"
RED = dict(body="🔴 **Change requested:** Handle missing input.", path="a.ts", line=2, side="RIGHT")
PAY = dict(commit_id=HEAD, body="A case remains.", event="REQUEST_CHANGES", comments=[RED])
CLOCK = dt.datetime(2026, 12, 17, 10, tzinfo=dt.timezone.utc)


class Safety(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name).resolve()
        self.run_id = "20261217-1000"
        self.folder = home / ".claude/pr-review-sweep/runs" / self.run_id / "ncu-ad-manager-123"
        self.folder.mkdir(parents=True)
        self.payload = self.folder / "payload.json"
        self.payload.write_text(json.dumps(PAY))
        (self.folder / "lane.json").write_text(json.dumps(dict(LANE, dir=str(self.folder), base_sha="a"*40)))
        self.home = home
        self.enterContext(patch.object(ps, "HOME", str(home / ".claude/pr-review-sweep")))
        self.enterContext(patch.object(ps, "now", return_value=CLOCK))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def test_parallel_discovery_keeps_partial_results(self):
        started = threading.Barrier(3,timeout=4)
        def jira(query):
            started.wait()
            return {}
        def search(flag):
            started.wait()
            if "requested" in flag:
                raise ps.GhError("request search unavailable")
            return [{"repository":{"name":"ncu-ad-manager"},"number":123}]
        def fetch(repo,n,*args):
            ctx = fixtures["ctx"](pull={"draft":True,"base":{"ref":"main","sha":"a"*40}})
            return {k:ctx[k] for k in ("pull","commits","reviews","review_comments","issue_comments","timeline")}
        self.enterContext(patch.object(ps,"jira_search",jira))
        self.enterContext(patch.object(ps,"gh_search",search))
        self.enterContext(patch.object(ps,"gh_open_prs",return_value=[]))
        self.enterContext(patch.object(ps,"fetch_pr",fetch))
        args = argparse.Namespace(run_dir=self.home/"discover")
        self.assertEqual(ps.cmd_discover(args),0)
        data = json.loads((args.run_dir/"discover.json").read_text())
        self.assertEqual(data["errors"],["request search unavailable"])
        self.assertEqual(data["skipped"],[{"pr":"ncu-ad-manager#123","reason":"draft"}])

    def test_parallel_payloads_get_separate_complete_receipts(self):
        start = threading.Barrier(3,timeout=4)
        def write(n):
            folder = self.folder.parent / f"ncu-ad-manager-{n}"
            folder.mkdir()
            payload = folder / "payload.json"
            payload.write_text(json.dumps(PAY))
            start.wait()
            result = subprocess.run([str(HERE/"write-receipt.sh"),"--profile","pull request review",
                                     "--clean","true","--history",'[{"mode":"recheck","checked":1,"confirmed":0}]',
                                     str(payload)], env=dict(os.environ, HOME=str(self.home)),
                                     check=True,capture_output=True,text=True)
            return Path(result.stdout.strip()),payload
        with ThreadPoolExecutor(3) as pool:
            receipts = list(pool.map(write,[124,125,126]))
        self.assertEqual(len({r for r,_ in receipts}),3)
        for receipt,payload in receipts:
            data = json.loads(receipt.read_text())
            self.assertTrue(data["clean"])
            self.assertEqual(data["targets"][0]["path"],str(payload))

    def test_literal_whitespace_and_invalid_patch_cannot_autoapprove(self):
        with patch.object(ps, "CLONES", str(self.home)):
            clone = self.home / LANE["repo"]
            clone.mkdir()
            (clone / ".git").mkdir()
            def fake(command, **kw):
                content = b'+const title = "Page Six";' if command[-1] == "old" else b'+const title = "PageSix";'
                return subprocess.CompletedProcess(command, 0, stdout=content if "diff" in command else "sha")
            with patch.object(subprocess, "run", side_effect=fake):
                self.assertIs(ps.own_patch_changed(LANE["repo"], "main", 123, "old", "new"), True)
            with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([],0,stdout="")):
                self.assertIsNone(ps.own_patch_changed(LANE["repo"], "main", 123, "old", "new"))

    def test_drafts_and_manual_dismissal(self):
        self.assertEqual(ps.classify(1, fixtures["ctx"](pull={"draft": True}, on_ticket=True))[0], "skip")
        timeline = [{"event":"review_dismissed","dismissed_review":{"review_id":1,"state":"approved"}}]
        ctx = fixtures["ctx"](reviews=[fixtures["review"]("DISMISSED")], timeline=timeline, patch_changed=lambda *_: False)
        self.assertEqual(ps.classify(1, ctx)[0], "rereview")

    def test_london_summer_winter_weekends(self):
        for stamp, allowed in [("2026-07-01T07:59",False), ("2026-07-01T08:00",True),
                               ("2026-12-17T08:59",False), ("2026-12-17T17:59",True),
                               ("2026-12-17T18:00",False), ("2026-12-19T10:00",False)]:
            self.assertEqual(ps.working_hours(dt.datetime.fromisoformat(stamp+"+00:00")), allowed)

    def test_late_run_cannot_post_record_or_unlock_successor(self):
        old = argparse.Namespace(run=self.run_id)
        self.assertEqual(ps.cmd_lock(old), 0)
        ps.now.return_value += dt.timedelta(minutes=51)
        self.assertFalse(ps.owns(self.run_id))
        self.assertEqual(ps.cmd_lock(argparse.Namespace(run="20261217-1051")), 0)
        self.assertEqual(ps.cmd_unlock(old), 3)
        self.assertEqual(ps.cmd_record(old), 3)
        self.assertTrue(ps.owns("20261217-1051"))

    def test_retry_context_is_bounded_and_only_for_the_same_head(self):
        missing = {"head": HEAD, "count": 2, "reason": "source " + "x"*900}
        self.assertEqual(ps.retry_details(missing, HEAD), {"attempt": 3, "retry_reason": missing["reason"][:600]})
        self.assertEqual(ps.retry_details(missing, "c"*40), {"attempt": 1})
        self.assertEqual(ps.retry_details({}, HEAD), {"attempt": 1})

    def test_retry_never_swallows_head_or_thread(self):
        args = argparse.Namespace(run=self.run_id,repo=LANE["repo"],pr=123,head=HEAD,outcome="retry",
                                  mode="new",reason="missing source",seen="11")
        ps.cmd_lock(args)
        for _ in range(3):
            ps.cmd_record(args)
        state = ps.load_state()
        self.assertEqual(state["prs"], {})
        self.assertEqual(state["seen"], {})
        self.assertEqual(state["retries"]["ncu-ad-manager#123"]["count"],3)

    def test_live_preflight(self):
        args = argparse.Namespace(file=str(self.payload))
        pull = fixtures["ctx"]()["pull"]
        pull["base"]["sha"] = "a"*40
        ps.cmd_lock(argparse.Namespace(run=self.run_id))
        for change, code in [({},0),({"draft":True},1),({"state":"closed"},1),
                             ({"head":{"sha":"c"*40}},1),({"base":{"sha":"d"*40}},1)]:
            with patch.object(ps,"gh_api",side_effect=[dict(pull,**change),[]]):
                self.assertEqual(ps.cmd_preflight(args),code)
        with patch.object(ps,"gh_api",side_effect=[pull,[fixtures["review"]("APPROVED",HEAD)]]):
            self.assertEqual(ps.cmd_preflight(args),1)

    def test_verdict_must_match_and_existing_review_does_not_hide_reply(self):
        ps.cmd_lock(argparse.Namespace(run=self.run_id))
        with self.assertRaisesRegex(ValueError,"disagrees"):
            ps.cmd_preflight(argparse.Namespace(file=str(self.payload),event="APPROVE"))
        pull = fixtures["ctx"]()["pull"]
        pull["base"]["sha"] = "a"*40
        f = self.folder/"reply-55.json"
        f.write_text(json.dumps({"body":"This is the guard."}))
        thread = dict(comment_ids=[56],reply_to=55,kind="review")
        lane = dict(LANE,mode="replies",threads=[thread],dir=str(self.folder),base_sha="a"*40)
        (self.folder/"lane.json").write_text(json.dumps(lane))
        comments = [fixtures["comment"](56,"author","2026-12-17T09:30:00Z",55)]
        args = argparse.Namespace(file=str(f),event="NONE")
        with patch.object(ps,"gh_api",side_effect=[comments,pull]) as api:
            self.assertEqual(ps.cmd_preflight(args),0)
            self.assertEqual(api.call_count,2)
        comments.append(fixtures["comment"](57,ps.ME,"2026-12-17T09:40:00Z",55))
        with patch.object(ps,"gh_api",return_value=comments), self.assertRaisesRegex(ValueError,"conversation changed"):
            ps.cmd_preflight(args)

    def test_exact_hunk_and_payload(self):
        hunks = right_hunks(DIFF)
        validate(LANE, self.payload.name, PAY, hunks)
        for change in (dict(event="APPROVE"),dict(commit_id="a"*40),dict(event="COMMENT"),
                       dict(comments=[]),dict(comments=[dict(RED, line=999)]),
                       dict(comments=[dict(RED,line=12,start_line=2,start_side="RIGHT")]),
                       dict(comments=[dict(RED,side="LEFT")])):
            with self.assertRaises(ValueError):
                validate(LANE, self.payload.name, dict(PAY,**change), hunks)
        with self.assertRaises(ValueError):
            validate(LANE, "reply-22.json", {"body":"hello"})

    def test_real_receipt_and_off_hours_veto(self):
        fake = self.home / "gh"
        fake.write_text("#!/bin/sh\n[ \"$1 $2\" = 'pr diff' ] || exit 91\ncat <<'EOF'\n"+DIFF+"EOF\n")
        fake.chmod(0o700)
        env = dict(os.environ, HOME=str(self.home),PR_SWEEP_HOME=ps.HOME,PATH=str(self.home)+":"+os.environ["PATH"])
        cmd = [str(HERE/"pr-check.sh"),"--repo","newsuk/ncu-ad-manager","--pr","123",str(self.payload)]
        self.payload.write_text(json.dumps(dict(PAY,event="APPROVE",comments=[dict(RED,line=999)])))
        rejected = subprocess.run(cmd,env=env,capture_output=True,text=True)
        self.assertNotEqual(rejected.returncode,0)
        self.assertIn("outside a single RIGHT hunk",rejected.stderr)
        self.assertFalse((self.home/".claude/receipts").exists())
        self.payload.write_text(json.dumps(PAY))
        approved = subprocess.run(cmd,env=env,capture_output=True,text=True)
        self.assertEqual(approved.returncode,0,approved.stderr)
        self.assertTrue(json.loads(Path(approved.stdout.strip().splitlines()[-1]).read_text())["clean"])
        call = {"tool_name":"Bash","tool_input":{"command":f"gh api repos/newsuk/ncu-ad-manager/pulls/123/reviews --input {self.payload}"}}
        hook = subprocess.run([str(HERE/"verify-receipt.sh")],input=json.dumps(call),env=env,capture_output=True,text=True)
        self.assertEqual(hook.returncode,2)
        self.assertIn("expired run",hook.stderr)

    @unittest.skipUnless(sys.platform == "darwin","requires macOS")
    def test_offline_runner(self):
        run = runpy.run_path(str(HERE/"pr-sweep-run.py"))["run"]
        wt = self.folder/"wt"
        wt.mkdir()
        (self.folder/"private").write_text("outside")
        probe = """const fs=require('fs'), assert=require('assert')
assert.strictEqual(process.env.SWEEP_TEST_SECRET,undefined)
assert.throws(()=>fs.readFileSync('../private'),{code:'EPERM'})
assert.throws(()=>fs.writeFileSync('../private','new'),{code:'EPERM'})
fs.writeFileSync('inside','allowed')
const socket=require('net').connect(12345,'127.0.0.1')
socket.on('error',e=>assert.strictEqual(e.code,'EPERM'))
socket.on('connect',()=>process.exit(3))"""
        with patch.dict(os.environ, SWEEP_TEST_SECRET="test"):
            self.assertEqual(run(wt,wt,["node","-e",probe]),0)
        self.assertEqual((self.folder/"private").read_text(),"outside")
        self.assertEqual((wt/"inside").read_text(),"allowed")

    def test_worktree_project_commands_require_the_runner(self):
        wt = self.folder/"wt"
        for command, expected in [(f"cd {wt} && npm run build",2),
                                  (f"python3 {HERE}/pr-sweep-run.py {wt} -- npm run build",0),
                                  (f"python3 {HERE}/pr-sweep-run.py {wt} -- npm run build && node app.js",2)]:
            call = {"tool_name":"Bash","tool_input":{"command":command}}
            r = subprocess.run([str(HERE/"verify-receipt.sh")],input=json.dumps(call),capture_output=True,text=True)
            self.assertEqual(r.returncode,expected,r.stderr)

    def test_source_names_cannot_redirect_credentials(self):
        with patch.object(ps, "atlassian") as reader:
            for kind, term in [("jira","SCB-1/../"),("page","https://example.org"),("search",'x" OR type')]:
                with self.assertRaises(ValueError):
                    ps.cmd_source(argparse.Namespace(kind=kind,term=term,offset=0))
            reader.assert_not_called()


class History(unittest.TestCase):
    def test_archived_reviews(self):
        runs = Path.home()/".claude/pr-review-sweep/runs"
        if not (runs/"20261215-1101").exists():
            self.skipTest("local archive absent")
        replay = runpy.run_path(str(HERE/"pr-sweep-replay.py"))["replay"]
        results = {(d.parent.name, lane["n"]): status for d,lane,status in replay(runs,Path(ps.CLONES))}
        for key, expected in [(("20261215-1101",3639),"accepted"),(("20261215-1223",3639),"accepted"),
                              (("20261215-1601",34),"too many inline findings"),(("20261216-1210",3638),"draft PR"),
                              (("20261203-1353",3617),"wrong commit"),(("20261210-1501",3622),"accepted")]:
            self.assertEqual(results[key],expected)


if __name__ == "__main__":
    unittest.main()
